"""Select an expert and capability set without dispatching tools.

A turn is read in order: the deterministic gate decides whether it is for the assistant at
all, the fast candidates answer what they can without a model, and the classifier is asked
only where the keyword and embedding evidence is ambiguous. Nothing here trusts the
transcription's punctuation, which is a guess about the speaker, not about the listener.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
import re
from typing import Literal, Protocol
import unicodedata

from pydantic import BaseModel, Field

from .catalog import Catalog, RoutingConfig
from .devices import IntentCandidate, device_candidate, media_candidate
from .gate import UNSAID, asks_for_an_answer, gate, keyword_hits, repeated, signals
from .personal import personal_candidate
from .timers import LABELLED_TIMER, timer_parameters

CONTROL = re.compile(r"^(?:please\s+|could you\s+|can you\s+)?(?:turn|switch|toggle|dim|brighten|set|stop|start|lock|unlock)\b")
MULTI = re.compile(r"\b(?:and then|then|also|and (?:play|turn|switch|set|open|close|start|stop|add|find))\b")
HOUSE_LIGHT_SCRIPT = re.compile(r"^script\.all_lights_(?:on|off|max_brightness)$")
HOUSE_WIDE = re.compile(
    r"\b(?:all|every) (?:of )?(?:the |our |my )?(?:lights?|lamps?|rooms?)\b|"
    r"\b(?:every|each) (?:single )?(?:light|lamp|room)\b|"
    r"\b(?:everywhere|(?:whole|entire) (?:house|home|flat|apartment|place)|house[- ]?wide)\b|"
    r"^(?:switch|turn) (?:off )?(?:all|everything)(?: off)?$"
)
HOUSE_COMMAND = re.compile(r"^(?:kill\b|(?:all (?:the )?)?lights? (?:on|off|at full)\b)")
HOUSE_EXCLUSION = re.compile(r"\b(?:except|excluding|not)\b")
LOCAL_FIXTURE = re.compile(
    r"\b(?:office|kitchen|bed\s*room|bath\s*room|hall(?:way)?|living\s*room|lounge|kids?|children'?s?|"
    r"nursery|food\s*zone|floor\s*lamp|ceiling|night\s*lights?|flood\s*lights?|couch|fan|tv|"
    r"here|this room|my room)\b"
)
READ_QUERIES = (
    (re.compile(r"^(?:what(?:'s| is) (?:the )?(?:[a-z']+ ){0,3}(?:temperature|temp)(?: .+)?|"
                r"how (?:warm|hot|cold) is (?:it )?(?:in )?(?:the )?.+)$"), "climate.read", "climate"),
    (re.compile(r"^(?:is|was) (?:the )?(?:front )?door (?:locked|unlocked|open)$"), "door.read", "openings"),
    (re.compile(r"^(?:what(?:'s| is) (?:(?:this|currently|now) )?playing|"
                r"what song is (?:this|playing|on)|who is singing)(?: .+)?$"), "media.read", "media"),
)
# How sure the classifier must be about the topic before the router acts on its verdict.
CLASSIFIER_MIN_CONFIDENCE = .55
# How sure it must be that the words were meant for the assistant at all, which is a
# different question from how sure it is about the topic. A room with the television on
# asks for more, because most of what the microphone hears there is not for us.
ADDRESSED_THRESHOLD = .5
MEDIA_ADDRESSED_THRESHOLD = .7
# The score a turn with no signal at all carries, so something has to answer it.
FALLBACK_SCORE = .34
# The classifier's own model call, and the longest it waits for a model slot first. The wait
# is kept apart so a busy endpoint costs the turn a short, known delay and never eats into
# the time the verdict itself needs (turns 1436, 2169, 2170). The router gives both, and a
# little more, before it stops waiting; the route itself has 2.5 s.
CLASSIFIER_SECONDS = 1.9
CLASSIFIER_SLOT_SECONDS = .4
# With the routing model down there is nothing else to wait for, and a spare on a smaller
# machine needs about three seconds for a verdict.
SPARE_SECONDS = 4.0
CLASSIFY_DEADLINE_SECONDS = SPARE_SECONDS + CLASSIFIER_SLOT_SECONDS + .1
# The reasons that say the words were for the assistant. An ignore that gives one of them
# contradicts itself (turn 1432: ignore=true, reason=followup) and does not stand.
ADDRESSED_REASONS = frozenset({"request", "greeting", "followup"})
# How soon after a reply the next words are taken as part of the same conversation, when no
# classifier can say otherwise.
CONVERSATION_SECONDS = 30
# Without a wake word the classifier asks separately who was spoken to: real follow-ups came
# back at .73 and up, remarks at .55 and below (114 lines, 22 Dec 2026).
UNPROMPTED_THRESHOLD = .6
# The longest question answered on its shape alone when the classifier gave no verdict.
QUESTION_WORDS = 14
# A question word anywhere in the words: "In horsepower terms, what would BHP stand for?".
QUESTION_WORD = re.compile(r"\b(?:what|which|who|whose|when|where|why|how)\b", re.I)
ONCE_MORE = re.compile(r"^(?:please )?(?:(?:say|do|repeat|try) (?:that|it)(?: again)?|again|another(?: one)?|one more)"
                       r"(?:,? please)?[.!?]*$", re.I)


def asks_by_shape(text: str, read) -> bool:
    """Whether the words alone look like a question or a request, for a quiet room whose
    classifier gave no verdict: "And tomorrow?" is asked of somebody (22 Dec 2026)."""
    if ONCE_MORE.match(text):
        return True
    if read.word_count > QUESTION_WORDS:
        return False
    if read.request_opening and read.word_count >= 3 and (
            read.has_question_mark or not read.third_person_narrative):
        return True
    return read.has_question_mark and (2 <= read.word_count <= 4 or bool(QUESTION_WORD.search(text)))


# The reasons only a microphone has: a typed turn never overhears anything (turn 1589).
OVERHEARD_REASONS = frozenset({"overheard_media", "overheard_people"})
TIMER_COMMANDS = (
    (re.compile(r"^(?:cancel|clear|stop|delete|remove) all (?:the |my )?(?:timers?|alarms?)\b"), "timer.cancel_all"),
    (re.compile(r"^(?:cancel|clear|stop|delete|remove) (?:the |my )?(?:\w+ )?(?:timers?|alarms?)\b"), "timer.cancel"),
    (re.compile(r"^(?:(?:how (?:long|much time) (?:is )?left|time (?:left|remaining)).*\b(?:timer|alarm)\b|"
                r"how (?:long|much time) (?:is |do i have |have i got )?left(?: now)?|"
                r"(?:status of|list|show|check) (?:the |my |any )?(?:timers?|alarms?)|"
                r"(?:do i have any|are there any) (?:timers?|alarms?)(?: (?:running|active))?)$"), "timer.read"),
    (re.compile(r"^(?:set|start|put|make) (?:a |an |the )?(?:timer|alarm)\b"), "timer.create"),
    (LABELLED_TIMER, "timer.create"),
    (re.compile(r"^(?:remind (?:me|us)|wake me up)\b"), "reminder.create"),
)


# Who is answering, and what the classifier decided about the turn.
Persona = Literal["mycroft", "archer", "bob"]
ClassifierStatus = Literal["selected", "unavailable", "timeout", "rescued", "low_confidence"]
SpeakerStatus = Literal["recognized", "probable", "unknown"]


def answers_question(text: str, question: str | None, catalog: Catalog) -> bool:
    """Whether a turn in a reopened window answers the question that opened it.

    A yes or a no, a quantity, a room, a known name or device, or a word the question
    itself asked for. Anything else is the room talking to itself, and the window closes.
    """
    if catalog.ack.fullmatch(text) or catalog.quantity.fullmatch(text):
        return True
    if text in catalog.room_aliases or text in catalog.areas or text in catalog.speakers:
        return True
    if text in catalog.people.values() or text in catalog.entities:
        return True
    said = {word for word in re.findall(r"\w+", text.casefold()) if word not in UNSAID}
    asked = {word for word in re.findall(r"\w+", (question or "").casefold()) if word not in UNSAID}
    return bool(said & asked)


class RoutingInput(BaseModel):
    text: str = Field(max_length=8192)
    voice: bool = True
    persona: Persona = "mycroft"
    area: str | None = Field(default=None, max_length=128)
    user_id: str | None = Field(default=None, max_length=128)
    previous_expert: str | None = Field(default=None, max_length=64)
    previous_capabilities: list[str] = Field(default_factory=list, max_length=20)
    previous_reply: str | None = Field(default=None, max_length=2048)
    previous_turn_age_seconds: float | None = Field(default=None, ge=0)
    speaker_status: SpeakerStatus | None = None
    language: str | None = Field(default=None, max_length=35)
    previous_text: str | None = Field(default=None, max_length=8192)
    previous_text_age_seconds: float | None = Field(default=None, ge=0)
    satellite_id: str | None = Field(default=None, max_length=255)
    # Heard through a microphone that stayed open after an answer: no wake word came first,
    # so the words themselves have to show they are for the assistant.
    unprompted: bool = Field(default=False, json_schema_extra={"x-biflok-versioned": True})


class RouteResult(BaseModel):
    lane: Literal["silent", "tier0", "tier1", "tier2"]
    expert: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    followup: Literal["none", "fresh", "stale"] = "none"
    reason: str
    margin: float | None = None
    candidate: IntentCandidate | None = None
    room: str | None = None
    identity_resolved: bool | None = None
    classifier: ClassifierStatus | None = None
    classifier_reason: str | None = None
    addressed_to_assistant: float | None = None
    # The signal that showed a voice turn the wake word never introduced was meant for us.
    addressed_by: str | None = None
    routing_revision: int | None = None


class ModelRoute(BaseModel):
    expert: str
    capabilities: list[str] = Field(max_length=64)
    confidence: float = Field(ge=0, le=1)
    room: str | None = Field(default=None, max_length=128)
    ignore: bool = False
    # How sure the classifier is that the words were for the assistant, kept apart from
    # how sure it is about the topic.
    addressed_to_assistant: float | None = Field(default=None, ge=0, le=1)
    # Why it decided, for the diagnostics.
    reason: Literal["request", "greeting", "followup", "overheard_media", "overheard_people",
                    "reaction", "fragment"] | None = None


@dataclass(frozen=True)
class ClassifierContext:
    """What the classifier is told about a turn beside its words.

    The media fields stay ``None`` until the ambient media context reaches the router;
    the shape is here so the classifier prompt does not change when it does.
    """

    previous_expert: str | None = None
    area: str | None = None
    media_active: bool = False
    media_title: str | None = None
    speaker_status: str | None = None
    seconds_since_last_reply: float | None = None
    previous_reply: str | None = None
    addressed: bool = False
    # The satellite and the normalized words, which name one repeated line.
    cache_key: str | None = None
    # The same words again at this satellite: somebody who was not heard the first time,
    # so a remembered ignore is asked again instead of replayed (turn 1433).
    repeated: bool = False
    # Whether the words were spoken at a microphone or typed.
    voice: bool = True
    # The microphone was still open after an answer; nobody said the wake word.
    unprompted: bool = False


@dataclass(frozen=True)
class RouteLimits:
    """The thresholds the household tunes for its noise gate (the saved voice settings)."""

    classifier_min_confidence: float = CLASSIFIER_MIN_CONFIDENCE
    addressed_threshold: float = ADDRESSED_THRESHOLD
    media_addressed_threshold: float = MEDIA_ADDRESSED_THRESHOLD

    @classmethod
    def from_settings(cls, settings) -> "RouteLimits":
        return cls(
            classifier_min_confidence=settings.classifier_min_confidence,
            addressed_threshold=settings.addressed_threshold,
            media_addressed_threshold=settings.media_addressed_threshold,
        )


@dataclass(frozen=True)
class Intake:
    text: str
    addressed: bool
    raw: str


# The wake word may follow a few words of throat-clearing: "Okay so Mycroft, turn it up".
WAKE_WORDS = 5


def wake_word(text: str, wake: re.Pattern, words: int = WAKE_WORDS) -> str | None:
    """The turn without its wake word, or None when the words address nobody.

    The pattern is anchored at the start of whatever it is given, so each of the first
    few words is offered to it in turn.
    """
    starts = [0, *(match.end() for match in re.finditer(r"\s+", text))][:words]
    for start in starts:
        if matched := wake.match(text[start:]):
            return text[:start] + text[start + matched.end():]
    return None


def intake(request: RoutingInput, catalog: Catalog) -> Intake:
    raw = unicodedata.normalize("NFKC", request.text).replace("’", "'").strip()
    text = " ".join(raw.casefold().split())
    wake = catalog.bob_wake if request.persona == "bob" else catalog.wake
    stripped = wake_word(text, wake)
    addressed = stripped is not None
    if stripped is not None:
        text = " ".join(stripped.split())
    for rule, value, count in catalog.aliases:
        # JavaScript replacements use $1 rather than Python's \g<1>.
        text = rule.sub(re.sub(r"\$(\d+)", r"\\g<\1>", value), text, count=count)
    return Intake(text.strip(), addressed, wake.sub("", raw, count=1).strip())


def followup(request: RoutingInput, text: str, catalog: Catalog) -> Literal["none", "fresh", "stale"]:
    age = request.previous_turn_age_seconds
    is_short = bool(catalog.ack.fullmatch(text) or catalog.quantity.fullmatch(text))
    if age is not None:
        if catalog.challenge.search(text) and age <= catalog.challenge_seconds:
            return "fresh"
        if is_short and age <= catalog.short_seconds and (request.previous_reply or "").rstrip().endswith("?"):
            return "fresh"
    return "stale" if is_short else "none"


def fast_candidate(
    text: str, room: str | None, catalog: Catalog, playback_states: Mapping[str, str] | None = None,
) -> IntentCandidate | None:
    bare = re.sub(r"^(?:(?:please|could you|can you|would you|will you)[, ]+)+", "", text).rstrip(".?!")
    bare = re.sub(r"(?:,? please|,? thanks)$", "", bare)
    if MULTI.search(bare):
        return None
    for rule, target, verb, any_position in catalog.scripts:
        if HOUSE_LIGHT_SCRIPT.fullmatch(target):
            aliases = (alias for alias, entity in catalog.entities.items()
                       if entity.startswith("light.") and alias not in {"light", "lights", "all lights"})
            if (not (CONTROL.match(bare) or HOUSE_COMMAND.match(bare)) or not HOUSE_WIDE.search(bare)
                    or LOCAL_FIXTURE.search(bare) or HOUSE_EXCLUSION.search(bare)
                    or any(re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", bare) for alias in aliases)):
                continue
            matched = rule.search(bare)
        else:
            matched = rule.search(bare) if any_position else rule.match(bare)
        if matched:
            return IntentCandidate(operation=f"script.{verb.removeprefix('script.')}", capability="tv" if "tv" in bare else "home_status", target=target)
    if not re.search(r"\b(?:outside|outdoors?|weather|forecast)\b", bare):
        for rule, operation, capability in READ_QUERIES:
            if rule.fullmatch(bare):
                return IntentCandidate(operation=operation, capability=capability)
    if candidate := media_candidate(bare, room, catalog, playback_states) or device_candidate(bare, room, catalog):
        return candidate
    for rule, operation in TIMER_COMMANDS:
        if rule.search(bare):
            parameters = timer_parameters(bare) if operation.endswith(".create") else {}
            return IntentCandidate(operation=operation, capability="timers", parameters=parameters)
    return None


def home_capabilities(capabilities: Mapping) -> set[str]:
    """The capabilities the home expert answers for."""
    return {name for name, capability in capabilities.items() if capability.expert == "home"}


SemanticSearch = Callable[[str], Awaitable[dict[str, float]]]
Classifier = Callable[[str, set[str], ClassifierContext], Awaitable[ModelRoute | None]]


class SemanticIndex(Protocol):
    """A semantic search the live router rebuilds for another routing revision."""

    def for_config(self, config: RoutingConfig) -> SemanticSearch: ...


class Router:
    def __init__(self, catalog: Catalog, semantic: SemanticSearch | None = None,
                 classifier: Classifier | None = None, limits: RouteLimits | None = None) -> None:
        self.catalog = catalog
        self.semantic = semantic
        self.classifier = classifier
        self.limits = limits or RouteLimits()

    def keyword_hits(self, text: str) -> set[str]:
        return keyword_hits(self.catalog, text)

    async def classify(self, text: str, hints: set[str], context: ClassifierContext
                       ) -> tuple[ModelRoute | None, ClassifierStatus | None]:
        """Ask the classifier, which never raises and never outlives its own deadline."""
        assert self.classifier is not None
        try:
            async with asyncio.timeout(CLASSIFY_DEADLINE_SECONDS):
                return await self.classifier(text, hints, context), None
        except TimeoutError:
            return None, "timeout"

    async def route(
        self, request: RoutingInput, *, playback_states: Mapping[str, str] | None = None,
        trusted_user_id: str | None = None, prefer_classifier: bool = False,
        media_active: bool | None = None, media_title: str | None = None,
    ) -> RouteResult:
        capabilities = self.catalog.config.capabilities
        experts = self.catalog.config.experts
        normalized = intake(request, self.catalog)
        text = normalized.text
        continuation = followup(request, text, self.catalog)
        person = self.catalog.people.get(trusted_user_id) if trusted_user_id else None
        # A caller-supplied user ID is a hint. Only the authenticated transport
        # or an isolated replay can supply the verified principal.
        identity_resolved = bool(person) if trusted_user_id or request.user_id else None
        personal = personal_candidate(normalized.raw, self.catalog, person)
        if personal and (continuation != "fresh" or personal.capability == "openings"):
            return RouteResult(lane="tier0", expert=capabilities[personal.capability].expert,
                               capabilities=[personal.capability], reason=personal.reason,
                               candidate=personal.candidate, identity_resolved=identity_resolved,
                               followup=continuation)
        gate_signals = signals(request, normalized, continuation, self.catalog, playback_states)
        if silent := gate(request, normalized, continuation, self.catalog, gate_signals):
            return silent
        # A window that reopened after a question belongs to that question's answer: a
        # request of its own may wait for the next turn, the room's chatter may not.
        # In a quiet room, within half a minute, the classifier is asked instead: "Ten minutes,
        # please" and "Yes, as I told you" were answers no rule recognised.
        still_talking = (self.classifier is not None and not (
                             gate_signals.media_active if media_active is None else media_active)
                         and gate_signals.seconds_since_reply is not None
                         and gate_signals.seconds_since_reply <= CONVERSATION_SECONDS)
        if (request.voice and continuation != "fresh" and not gate_signals.addressed and not still_talking
                and not gate_signals.request and not gate_signals.decisive
                and asks_for_an_answer(request, self.catalog)
                and not answers_question(text, request.previous_reply, self.catalog)):
            return RouteResult(lane="silent", reason="offtopic_followup", followup=continuation)
        hits = self.keyword_hits(text)
        candidate = None if continuation == "fresh" else fast_candidate(text, request.area, self.catalog, playback_states)

        if candidate:
            return RouteResult(lane="tier0", expert=capabilities[candidate.capability].expert,
                               capabilities=[candidate.capability], reason="deterministic", candidate=candidate,
                               identity_resolved=identity_resolved,
                               followup=continuation)

        decisive = {cap for cap in hits if cap != "chitchat"}
        limits = self.limits
        playing = gate_signals.media_active if media_active is None else media_active
        unprompted = request.voice and request.unprompted and not gate_signals.addressed
        sure = UNPROMPTED_THRESHOLD if unprompted and not playing else limits.media_addressed_threshold
        # A topic match can come from overheard speech, even with keyword hits.
        possible_background = request.voice and (
            gate_signals.background or gate_signals.long_utterance or unprompted)
        unaddressed_voice = request.voice and not gate_signals.addressed and not decisive
        # Home Assistant strips the wake word before the transcript reaches us, so on a
        # satellite `addressed` is almost never true. These are the signals that still show
        # the words were meant for us, and an unsure routing decision must not overrule them.
        addressed_by = next((name for name, shown in (
            ("wake_word", gate_signals.addressed),
            ("request", gate_signals.request),
            ("keyword", bool(decisive)),
            ("speaker", gate_signals.speaker_status == "recognized"),
            ("followup", continuation == "fresh"),
            ("reply_topic", gate_signals.continues_reply),
        ) if shown), None)
        plausible_request = addressed_by is not None
        forced_home = ("tv" in hits and "media" not in hits) or bool(
            CONTROL.search(text) and any(capabilities[cap].expert == "home" for cap in hits)
        )
        # A reply still fresh enough to be challenged is one the words may be answering, so the
        # classifier hears what it was about (turn 1432 lost "rally dirt" without it).
        recent_reply = (request.previous_turn_age_seconds is not None
                        and request.previous_turn_age_seconds <= self.catalog.challenge_seconds)
        context = ClassifierContext(
            previous_expert=request.previous_expert if continuation == "fresh" or recent_reply else None,
            area=request.area,
            media_active=playing,
            media_title=media_title,
            speaker_status=gate_signals.speaker_status,
            seconds_since_last_reply=gate_signals.seconds_since_reply,
            previous_reply=(request.previous_reply or "")[-200:] or None,
            addressed=gate_signals.addressed,
            cache_key=f"{request.satellite_id or request.area or ''}|{'open|' if unprompted else ''}{text}" if request.voice else f"typed|{text}",
            unprompted=unprompted,
            repeated=request.voice and repeated(request, text, self.catalog),
            voice=request.voice,
        )
        # The classifier and the embedding search are two readings of the same words, so
        # they run together instead of one after the other.
        review = None
        if self.classifier is not None and not forced_home and (
                possible_background or prefer_classifier or unaddressed_voice or continuation == "fresh"):
            review = asyncio.create_task(self.classify(text, decisive, context))

        scores: dict[str, float] = dict.fromkeys(hits, .82)
        if self.semantic:
            semantic = await self.semantic(text)
            for name, score in semantic.items():
                if name in capabilities and score >= (.70 if hits else .55):
                    scores[name] = max(scores.get(name, 0), min(.79, score))
        if not scores:
            scores["general"] = FALLBACK_SCORE
        ranked = sorted(scores, key=lambda cap: (-scores[cap], cap))
        expert_scores: dict[str, float] = {}
        for cap in ranked:
            expert_scores.setdefault(capabilities[cap].expert, scores[cap])
        ranked_experts = list(expert_scores)
        expert = ranked_experts[0]
        # How far the leading expert leads the next one. A single expert leads nobody, so its
        # own score is the margin; a turn with no signal at all has no margin to report.
        margin: float | None
        if len(ranked_experts) > 1:
            margin = expert_scores[expert] - expert_scores[ranked_experts[1]]
        else:
            margin = None if ranked == ["general"] else expert_scores[expert]
        if forced_home:
            expert = capabilities["tv"].expert if "tv" in hits else "home"
        elif continuation == "fresh" and request.previous_expert in experts:
            expert = request.previous_expert
            inherited = {name for name in request.previous_capabilities if name in capabilities}
            if not hits and inherited:
                scores = dict.fromkeys(inherited, .82)
                ranked = sorted(scores)
        elif "weather" in hits:
            expert = capabilities["weather"].expert
        elif "frontdoor" in hits:
            expert = capabilities["frontdoor"].expert

        classifier_status: ClassifierStatus | None = None
        classifier_reason: str | None = None
        ambiguous = (unaddressed_voice or continuation == "fresh" or ranked == ["general"]
                     or (margin is not None and margin < .10))
        multiple_clauses = MULTI.search(text) or re.search(r"[.!?;]\s+\w", text)
        broader_review = prefer_classifier and (len(ranked_experts) > 1 or bool(multiple_clauses))
        reviewed = self.classifier is not None and (
            possible_background or broader_review or (not forced_home and ambiguous))
        proposed = None
        if reviewed:
            proposed, classifier_status = await (review or asyncio.create_task(
                self.classify(text, decisive, context)))
            low = proposed is not None and proposed.confidence < limits.classifier_min_confidence
            if proposed is None:
                classifier_status = classifier_status or "unavailable"
            elif low:
                classifier_status = "low_confidence"
            # A "reaction" is dropped as chatter below even when the verdict does not say ignore.
            if proposed is not None and (proposed.ignore or proposed.reason == "reaction") and (
                    proposed.reason in ADDRESSED_REASONS
                    or ((gate_signals.second_person or gate_signals.request_opening) and not playing
                        and proposed.reason == "reaction"
                        and (proposed.addressed_to_assistant or 0) >= (
                            limits.media_addressed_threshold if gate_signals.has_question_mark else .9))
                    or (not request.voice and proposed.reason in OVERHEARD_REASONS)):
                # An ignore whose own reason says the words were for us, or one that says a
                # typed turn was overheard, is not a verdict to act on: the topic it gives
                # still is.
                proposed = proposed.model_copy(update={
                    "ignore": False,
                    "reason": (None if proposed.reason in OVERHEARD_REASONS
                               else "request" if proposed.reason == "reaction" else proposed.reason),
                })
            if proposed is not None:
                classifier_reason = proposed.reason
                background_chatter = proposed.expert in {"chat", "generalist"} and not decisive
                # A verdict stands unless the words prove they were meant for us: a wake word,
                # a request the gate can read, a topic it can act on, or an open question. An
                # unsure verdict counts for less: at a speaker nobody knows it stands whatever
                # the words say.
                evidence = (gate_signals.addressed or gate_signals.request or bool(decisive)
                            or continuation == "fresh" or gate_signals.continues_reply)
                overruled = evidence and not possible_background and not (
                    low and request.voice and gate_signals.speaker_status != "recognized")
                # An explicit ignore always stands, and so does a confident verdict of
                # chatter. An unsure chatter verdict is left to the rules below, which keep a
                # request the room plausibly made answerable.
                # Small talk said to us is small talk, not the room's: "Thanks!", "What's 15% of
                # 840?" and "I'm cold." were heard, judged to be for us and then dropped for
                # their topic. A room that is playing something still has to be surer.
                spoken_to_us = (proposed.reason in ADDRESSED_REASONS
                                and (proposed.addressed_to_assistant or 0) >= (
                                    sure if playing or unprompted else limits.addressed_threshold))
                stands = proposed.ignore or (background_chatter and not low and not spoken_to_us)
                if request.voice and stands and not overruled:
                    reason = "classifier_ignore_low" if low else "classifier_ignore"
                    return RouteResult(lane="silent", reason=reason, followup=continuation, classifier="selected",
                                       classifier_reason=classifier_reason,
                                       addressed_to_assistant=proposed.addressed_to_assistant)
                # A room playing the television or music has to be surer than a quiet one
                # before it hears a request in words no wake word introduced.
                media_strict = playing and not decisive
                # So does a verdict that says it overheard somebody and then guesses it was for us.
                overheard = proposed.reason in OVERHEARD_REASONS and not decisive
                threshold = (sure if media_strict or overheard or unprompted
                             else limits.addressed_threshold)
                if proposed.ignore:
                    classifier_status = "rescued"
                # An unsure chat or generalist verdict is the television talking, not an
                # invitation to research the topic (the n8n lowConfidenceChat rule).
                elif (low and background_chatter and unaddressed_voice and not plausible_request
                        and continuation != "fresh"):
                    return RouteResult(lane="silent", reason="low_confidence_chat", followup=continuation,
                                       classifier="selected", classifier_reason=classifier_reason)
                # Without a wake word, the classifier's own reading of whether the words were
                # for the assistant decides, whatever the topic is. Words that take up the
                # reply just given answer it, whatever the classifier guessed.
                elif (request.voice and not gate_signals.addressed and (unprompted or not gate_signals.continues_reply)
                        and proposed.addressed_to_assistant is not None
                        and proposed.addressed_to_assistant < threshold):
                    return RouteResult(lane="silent",
                                       reason="media_unaddressed" if media_strict else "unaddressed",
                                       followup=continuation, classifier="selected",
                                       classifier_reason=classifier_reason,
                                       addressed_to_assistant=proposed.addressed_to_assistant)
                elif not low and proposed.expert in experts:
                    accepted = decisive | {cap for cap in proposed.capabilities if cap in capabilities}
                    return RouteResult(lane="tier2", expert=proposed.expert, capabilities=sorted(accepted or {"general"}),
                                       followup=continuation, reason="structured_router", room=proposed.room,
                                       margin=None if margin is None else round(margin, 3),
                                       classifier="selected", classifier_reason=classifier_reason,
                                       addressed_to_assistant=proposed.addressed_to_assistant)
        elif review is not None:
            # The verdict turned out not to be needed; a cancelled task never fails the turn.
            review.cancel()
            await asyncio.gather(review, return_exceptions=True)
        if request.voice and gate_signals.long_utterance:
            return RouteResult(lane="silent", reason="overlong_utterance", followup=continuation,
                               classifier=classifier_status, classifier_reason=classifier_reason)
        # Nothing the classifier said can be acted on and the words never asked us anything:
        # on voice that is the room talking, and a generalist must not pick it up. A request
        # the words or the speaker already vouched for is answered by the generalist instead.
        # Words that follow a reply within half a minute in a quiet room carry on with it.
        in_conversation = (not playing and gate_signals.seconds_since_reply is not None
                           and gate_signals.seconds_since_reply <= CONVERSATION_SECONDS)
        # So does a short question in a quiet room: a wake word opened the microphone, and nobody
        # on a television is there to have asked it ("What's 432 plus 144?").
        asked = not playing and asks_by_shape(text, gate_signals)
        if (((unaddressed_voice and not plausible_request and not in_conversation and not asked)
                or unprompted)
                and classifier_status in {"unavailable", "timeout"}):
            return RouteResult(lane="silent", reason="classifier_unavailable", followup=continuation,
                               classifier=classifier_status)
        # A command to a device that the classifier could not read is still a command to a
        # device: the home expert takes it, and nobody is asked what was meant (turn 2170,
        # "Please turn it off then.").
        if (classifier_status in {"unavailable", "timeout"} and gate_signals.imperative_verb
                and CONTROL.match(text) and "home" in experts and not (hits - home_capabilities(capabilities))):
            inherited = {name for name in request.previous_capabilities
                         if name in capabilities and capabilities[name].expert == "home"}
            return RouteResult(lane="tier1", expert="home",
                               capabilities=sorted(decisive or inherited or {"lights"} & capabilities.keys()
                                                   or {"general"}),
                               followup=continuation, reason="house_command", classifier=classifier_status,
                               addressed_by=addressed_by)
        # Words that take up the reply just given carry on with whoever gave it.
        if (gate_signals.continues_reply and not hits and request.previous_expert in experts
                and ranked == ["general"]):
            inherited = {name for name in request.previous_capabilities if name in capabilities}
            return RouteResult(lane="tier1", expert=request.previous_expert,
                               capabilities=sorted(inherited or {"general"}), followup=continuation,
                               reason="reply_topic", classifier=classifier_status,
                               classifier_reason=classifier_reason, addressed_by=addressed_by)
        selected = decisive or {cap for cap in ranked if scores[cap] >= scores[ranked[0]] - .08}
        return RouteResult(lane="tier1", expert=expert, capabilities=sorted(selected),
                           followup=continuation, reason="keyword" if hits else ("semantic" if ranked != ["general"] else "fallback"),
                           margin=None if margin is None else round(margin, 3), classifier=classifier_status,
                           classifier_reason=classifier_reason, addressed_by=addressed_by)
