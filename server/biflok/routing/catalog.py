"""Default routing catalog and the private Mycroft overlay."""

from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


@dataclass(frozen=True)
class Expert:
    description: str
    max_iterations: int
    protected: bool = False


EXPERTS = {
    "home": Expert("Control and inspect household devices and sensors", 6, protected=True),
    "media": Expert("Play audio and manage playback or volume", 5),
    "research": Expert("Find information, forecasts, or news", 5),
    "organize": Expert("Manage calendars, lists, reminders, notes, and messages", 8),
    "nutrition": Expert("Meals, nutrition, exercise, and personal health tracking", 8),
    "chat": Expert("Greetings, small talk, and casual conversation", 2),
    "generalist": Expert("General questions and fallback", 6, protected=True),
}
PROTECTED_EXPERTS = frozenset(name for name, expert in EXPERTS.items() if expert.protected)


@dataclass(frozen=True)
class Capability:
    expert: str
    keywords: str
    examples: tuple[str, ...]


CAPABILITIES = {
    "lights": Capability("home", r"\b(lights?|lamps?|bulbs?|dim|brighten|brightness|lys|lamper?)\b",
                         ("Could you dim the bedroom lamp", "Make the kitchen lights brighter", "Sluk lyset i stuen")),
    "climate": Capability("home", r"\b(thermostat|heating|radiator|temperature|climate|warmer|colder)\b",
                          ("Turn up the heat in the bedroom", "Is it warm in the kitchen", "Hvad er temperaturen indenfor")),
    "openings": Capability("home", r"\b(doors?|windows?|locks?|unlock|locked)\b",
                            ("Is the front door open", "Lock the back door", "What windows are open")),
    "home_status": Capability("home", r"\b(presence|motion|co2|air quality|humidity|anyone home|who is home|smoke alarm)\b",
                               ("Is anyone in the house", "How is the indoor air", "Did the hallway detect movement")),
    "vacuum": Capability("home", r"\b(vacuum|hoover|clean the floor|clean the kitchen)\b",
                          ("Start the robot vacuum", "Send the hoover back to its dock", "Vacuum the hallway")),
    "tv": Capability("home", r"\b(tv|television|telly)\b",
                      ("Switch off the television", "Turn the TV on", "Is the TV still running")),
    "frontdoor": Capability("home", r"\b(who is at the door|camera|doorbell|what can you see)\b",
                             ("Who is standing at the door", "Check the front door camera", "What is on the doorstep")),
    "media": Capability("media", r"\b(music|songs?|play|pause|resume|skip|volume|playlist|album|track|spotify|musik)\b",
                         ("Put on some jazz", "Play the next song", "Pause the music", "Turn down the speaker", "Spil noget musik")),
    "weather": Capability("research", r"\b(weather|forecast|rain(?:ing|y|s)?|sunny|umbrella|vejret|regn)\b",
                           ("Will it rain this afternoon", "How windy will it be tomorrow", "Hvordan bliver vejret i morgen")),
    "research": Capability(
        "research",
        r"\b(look up|search the web|find out(?: properly)?|current news|headlines|who invented|fetch|"
        r"research(?:es|ed|ing)?|deep[ -]?(?:dive|research)|undersøg grundigt|"
        r"lav(?:e)? (?:en |et )?rapport|skriv(?:e)? (?:en |et )?rapport|"
        r"(?:write|make|do|create|produce) (?:me )?(?:a |an )?report|research report|"
        r"open (?:the|this) page|read (?:this|the) (?:link|page)|what does (?:this|the) page say|"
        r"hugging[ -]?face|checkpoints?|models?|released)\b",
        ("Look up the latest train strikes", "Tell me about new discoveries in astronomy",
         "Can you find a source for that", "What's in the news", "Read this page for me",
         "What does this link say", "Which model did Hugging Face release", "Any new model checkpoint",
         "Research heat pump efficiency", "Do a deep dive into heat pumps",
         "Find out properly about heat pumps", "Lav en rapport om varmepumper",
         "Undersøg grundigt om varmepumper", "Hurtigt research om varmepumper"),
    ),
    "lists": Capability("organize", r"\b(shopping list|groceries|to-do|todo list|add .* to (?:the |my )?list)\b",
                         ("Add milk to the shopping list", "What do I need to buy", "Check off bread", "Tilføj mælk til indkøbslisten")),
    "calendar": Capability("organize", r"\b(calendar|appointments?|meetings?|schedule|agenda|kalender)\b",
                            ("When is my next appointment", "What is on my schedule", "What are our plans this weekend")),
    "timers": Capability(
        "organize",
        r"\b(timers?|remind (?:me|us)|reminders?|countdown|wake me|alarms?|snooze|my reminders?|"
        r"cancel (?:my |the )?reminders?|every (?:day|week|month|monday|tuesday|wednesday|thursday|"
        r"friday|saturday|sunday))\b",
        ("Set a timer for five minutes", "Remind me to call the dentist",
         "How long is left on the timer", "Remind me to change the litterbox every Thursday morning",
         "Snooze my reminder for ten minutes", "Cancel my reminder about the bins"),
    ),
    "watches": Capability(
        "organize",
        r"\b(keep an (?:eye|watch)(?: on| out for)?|watch (?:for|out for)|tell me when|"
        r"let me know when|notify me when|alert me when|daily search|standing (?:task|order)|"
        r"check (?:every day|daily))\b",
        ("Keep an eye on new model releases", "Tell me when the washing machine is done", "Watch for the Qwen4 27B release",
         "Tell me when the release appears", "Do a daily search for Qwen4 27B"),
    ),
    "notes": Capability("organize", r"\b(make a note|take a note|note that|write (?:this|that) down|my notes)\b",
                         ("Write this down for later", "Take a note of the gate code hint", "What did I put in my notes")),
    "history": Capability("organize", r"\b(history|earlier|last night|recently|who came by)\b",
                           ("What happened earlier today", "Did anyone come by last night", "Check yesterday's activity")),
    "messaging": Capability("organize", r"\b(announce|broadcast|tell everyone|send .* a message|message [a-z]+|text (?:my )?(?!messages?\b)[a-z]+)\b",
                             ("Tell everyone dinner is ready", "Any new mail", "Make a house announcement", "Send Alex a message")),
    "nutrition": Capability(
        "nutrition",
        r"\b(calories?|kcal|protein|carbs?|carbohydrates?|fiber|fibre|macros?|macronutrients?|"
        r"micronutrients?|vitamins?|minerals?|nutrition|diet|meals?|meal plan(?:ning)?|meal board|"
        r"week board|planning board|breakfast|lunch|dinners?|snacks?|recipes?|foods?|eat|eating|ate|"
        r"hydration|water intake|drink(?:ing)?|drank|workouts?|work(?:ing)? out|exercise|"
        r"training(?: load| plan)?|gym|weight|weigh[- ]?in|weighing|scale|hrv|sleep(?:ing)?|slept|"
        r"sleep score|steps?|resting heart rate|"
        r"heart rate|recovery|pantry|pantrynanny|pantry[ -]?notes|kitchen notes|cycle|period|"
        r"menstruation|blood pressure|supplements?|principles?|allerg(?:y|ies)|medications?|symptoms?|"
        r"mood|health facts|health goals|health context|my health|health profile|health documents?|"
        r"health knowledge|knowledge search|shopping gap|food shopping|meal shopping|weekly shop|"
        r"weekly plan|log (?:my|our)|track (?:my|our)|logge (?:min|mit|mine)|tracke? (?:min|mit|mine)|"
        r"kalorier?|kaloriemål|kaloriefordeling|næring|næringsindhold|madplan(?:en)?|madlog|madvarer?|"
        r"fødevarer?|måltid(?:er)?|mellemmåltid(?:er)?|morgenmad|frokost|aftensmad|middagsmad|"
        r"spiste|spist|spiser|spise|makroer|makronæringsstoffer|kulhydrater?|fedt|vægt(?:en)?|"
        r"vejning|vejede|vejer|træning(?:sbelastning|splan)?|træne|trænet|løb|søvn(?:en)?|"
        r"sove|sovet|sov|skridt|hvilepuls|puls|blodtryk|cyklus|periode(?:n)?|menstruation|"
        r"kosttilskud|tilskud|vitaminer|mineraler|principper|princip|allergi(?:er)?|medicin(?:ering)?|"
        r"symptomer|symptom|humør|vand|væske|drukket|drikke|sundhed|sundhedsmål|sundhedsprofil|"
        r"sundhedsdata|sundhedsdokumenter|sundhedsoversigt|mit helbred|indkøbsliste|indkøb|"
        r"madindkøb|mangler|hvad skal vi spise|hvad skal vi have|uges madplan|familiemiddag|"
        r"spisekammer|beholdning)\b",
        ("Log an apple for breakfast", "How did I sleep last night", "How much protein did I eat", "What's on my meal plan",
         "Track my workout", "What was my blood pressure this morning", "Hvad er min madplan")),
    "memory": Capability("generalist", r"\b(remember that|keep in mind|don't forget|i prefer|my favourite|"
                         r"from now on|i like|i love|i hate|i don'?t like|call me|answer in|"
                         r"answer shorter|keep answers short|no emojis|without emojis)\b",
                          ("Remember that I prefer tea", "Keep in mind that I am allergic to peanuts", "What did I ask you to remember")),
    "chitchat": Capability("chat", r"^(?:hello|hi|hey|good (?:morning|night)|thanks|thank you|how are you)\b",
                            ("Good morning", "How are you doing", "Thank you for helping", "Hej med dig")),
    "general": Capability("generalist", r"(?!)",
                           ("Explain what this means", "Can you help me think through a problem", "What do you recommend")),
    "utilities": Capability(
        "generalist", r"\b(convert|how many days|what day of the week|time ?zone|local time)\b",
        ("Convert five miles to kilometres", "What day of the week is Christmas",
         "How many days until the first of May", "Find my current timezone", "The local time in Tokyo"),
    ),
}

# The one-word turns that mean something on their own: transport for what is playing, the
# shortest acknowledgements and greetings. It stands in for the list the n8n router kept; a
# saved seed with its own STANDALONE pattern replaces it (see :meth:`Catalog.load_overlay`).
STANDALONE_WORDS = """play pause unpause resume stop next skip mute unmute louder quieter softer
volume help thanks goodnight cheers yes yeah yep no nope ok okay sure right correct exactly continue again repeat
on off hi hey hello goodbye bye night morning done start finish
thank you good morning good night""".split()

# The ways a person withdraws a turn from the assistant. A seed may extend them (NOT_FOR_ME).
NOT_FOR_ME_PHRASES = (
    "never mind", "not you", "not for you", "not to you", "i wasn't talking to you",
    "i was not talking to you", "i wasn't asking you", "i wasn't speaking to you",
    "ignore that", "ignore this", "ignore it", "forget it", "forget that", "sorry wrong one",
    "sorry wrong person", "wrong one", "wrong person", "that wasn't for you", "that was not for you",
    "this isn't for you", "it wasn't for you",
)
# What a television says at itself between programmes, and the reactions to the room that
# open a short turn. These are the fragments the gate matches, and a saved revision adds
# plain words to them. Kept here so the console can show what a revision is extending.
CATCHPHRASE_PHRASES = (
    "previously on", "last time on", "coming up(?: next)?", "next up", "after the break",
    "after this break", "stay tuned", "brought to you by", "sponsored by", "subscribe",
    "don'?t forget to subscribe", "like and subscribe", "welcome back to", "thanks for watching",
)
REACTION_WORDS = (
    "oh", "ooh", "ow", "ah", "aah", "aw", "wow", "whoa", "oops", "ouch", "yikes", "hm+", "huh+",
    "mm+", "mhm", "right", "alright", "ahem", "damn(?:ed)?", "dammit", "jeez", "jesus", "christ",
    "god", "heck", "hell", "for (?:god|christ|fuck)'?s sake", "yes,? sir", "no,? (?:sir|ma'?am)",
)

# Names the transcription mangles, and the way the household says them, as the words are
# heard. A saved routing revision may extend the list; these are the built-in defaults.
NAME_ALIASES = (
    ("lord hugo", "hugo"),
    ("hugo", "hugo"),
    ("hugos", "hugo"),
    ("hugo", "hugo"),
    ("hugos", "hugo"),
)

TAG_CAPABILITY = {
    "temperature": "climate", "doors": "openings", "windows": "openings", "lock": "openings",
    "motion": "home_status", "presence": "home_status", "air": "home_status", "vision": "frontdoor",
    "news": "research", "broadcast": "messaging",
}


CatalogKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]


class ExpertConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: Phrase
    max_iterations: int = Field(ge=1, le=30)
    persona_tail: str = Field(default="", max_length=12000)


class CapabilityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expert: CatalogKey
    keyword_phrases: list[Phrase] = Field(default_factory=list, max_length=20)
    examples: list[Phrase] = Field(default_factory=list, max_length=20)
    prompt_fragment: str = Field(default="", max_length=12000)


class NameAlias(BaseModel):
    """One name the transcription mangles, and the way the household says it."""

    model_config = ConfigDict(extra="forbid")

    heard: Phrase
    spoken: Phrase


class GateWordLists(BaseModel):
    """The words the deterministic gate reads, which a saved revision may add to.

    Each list extends the built-in words in this module rather than replacing them, and an
    absent list, or an absent ``words`` object, leaves the built-in words alone.
    """

    model_config = ConfigDict(extra="forbid")

    # One-word turns that mean something on their own: "pause", "thanks".
    standalone: list[Phrase] = Field(default_factory=list, max_length=200)
    # Reactions to the room: "wow", "blimey".
    reactions: list[Phrase] = Field(default_factory=list, max_length=200)
    # Whole turns that take the last one back: "never mind", "not you".
    not_for_me: list[Phrase] = Field(default_factory=list, max_length=200)
    # What a television says at itself between programmes: "coming up next".
    catchphrases: list[Phrase] = Field(default_factory=list, max_length=200)
    # Names the transcription mangles: "hugo" is spoken as "hugo".
    aliases: list[NameAlias] = Field(default_factory=list, max_length=200)


class RoutingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experts: dict[CatalogKey, ExpertConfig] = Field(max_length=32)
    capabilities: dict[CatalogKey, CapabilityConfig] = Field(max_length=64)
    words: GateWordLists = Field(default_factory=GateWordLists)

    @model_validator(mode="before")
    @classmethod
    def keep_built_in_capabilities(cls, values):
        """Give a saved revision any built-in capability written after it was saved.

        The built-ins cannot be removed, so a revision stored before one existed keeps
        routing after an upgrade instead of failing to load; a revision that already
        names the capability is left exactly as it is.
        """
        if not isinstance(values, dict) or not isinstance(values.get("capabilities"), dict):
            return values
        missing = {
            name: {"expert": capability.expert, "examples": list(capability.examples)}
            for name, capability in CAPABILITIES.items() if name not in values["capabilities"]
        }
        if not missing:
            return values
        return {**values, "capabilities": {**values["capabilities"], **missing}}

    @model_validator(mode="after")
    def check_references(self) -> "RoutingConfig":
        if not PROTECTED_EXPERTS <= self.experts.keys():
            raise ValueError("The home and generalist experts are required")
        if not CAPABILITIES.keys() <= self.capabilities.keys():
            raise ValueError("Built-in capabilities are required")
        if any(cap.expert not in self.experts for cap in self.capabilities.values()):
            raise ValueError("Each capability must reference an existing expert")
        return self


def defaults(seed: dict | None) -> RoutingConfig:
    imported = seed["experts"] if seed else {}
    return RoutingConfig(
        experts={
            name: ExpertConfig(
                description=expert.description,
                max_iterations=imported.get(name, {}).get("max_iterations", expert.max_iterations),
            )
            for name, expert in EXPERTS.items()
        },
        capabilities={
            name: CapabilityConfig(expert=cap.expert, examples=list(cap.examples))
            for name, cap in CAPABILITIES.items()
        },
    )


def extended(base: re.Pattern, words: Sequence[str], *, suffix: str = "") -> re.Pattern:
    """The built-in pattern plus the words a saved revision adds, which still match."""
    if not words:
        return base
    extra = "|".join(re.escape(word.casefold()) for word in sorted(words, key=len, reverse=True))
    return re.compile(f"(?:{base.pattern})|(?:{extra}){suffix}", base.flags | re.I)


def alias_pattern(heard: str) -> re.Pattern:
    """One name as it is heard, matched whole so a longer name is not cut short."""
    return re.compile(r"(?<!\w)" + re.escape(heard.casefold()) + r"(?!\w)", re.I)


def pattern(raw: dict) -> re.Pattern:
    flags = raw["flags"]
    if set(flags) - set("gimsu"):
        raise ValueError("Unsupported Mycroft regular expression flags")
    return re.compile(raw["pattern"], sum(
        option for char, option in (("i", re.I), ("m", re.M), ("s", re.S)) if char in flags
    ))


class Catalog:
    def __init__(self, path: Path | None = None) -> None:
        seed = json.loads(path.read_text()) if path else None
        if seed and seed.get("version") != 1:
            raise ValueError("Unsupported Mycroft routing seed")
        self.seed = seed
        self.config = defaults(seed)
        self.keywords = [(re.compile(cap.keywords, re.I), (name,)) for name, cap in CAPABILITIES.items()]
        self.legacy_keywords: list[tuple[re.Pattern, tuple[str, ...]]] = []
        self.wake = re.compile(r"^(?:(?:hey|hi|hello|okay|ok|yo)[\s,.!]+)?(?:my\s*croft|microft|archer|biflok)\b[\s,.!?:;–—-]*", re.I)
        self.bob_wake = re.compile(r"^(?:(?:hey|hi|hello|okay|ok|yo)[\s,.!]+)?bob\b[\s,.!?:;–—-]*", re.I)
        self.aliases: list[tuple[re.Pattern, str, int]] = [
            (alias_pattern(heard), spoken, 0) for heard, spoken in NAME_ALIASES
        ]
        self.entities: dict[str, str] = {}
        self.people: dict[str, str] = {}
        self.door_people: frozenset[str] = frozenset()
        self.door_targets: dict[str, str] = {}
        self.notebooks: dict[str, str] = {}
        self.recipients: dict[str, str] = {}
        self.message_retraction: re.Pattern | None = None
        self.areas: dict[str, str] = {}
        self.room_aliases: dict[str, str] = {}
        self.speakers: dict[str, str] = {}
        self.group_player: str | None = None
        self.cinema_player: str | None = None
        self.scripts: list[tuple[re.Pattern, str, str, bool]] = []
        self.ack = re.compile(r"^(yes|yeah|yep|no|nope|ok|okay|sure|right|exactly|correct|please do|go ahead)[.!?]*$", re.I)
        self.quantity = re.compile(r"^\d+(?:[.,]\d+)?(?:\s*(?:grams?|g|seconds?|minutes?|hours?|degrees?))?[.!?]*$", re.I)
        self.challenge = re.compile(r"^(?:(?:but|and)\s+)?(?:are you sure|you sure|really|check again|double[ -]?check)\b", re.I)
        self.standalone = re.compile("^(?:" + "|".join(STANDALONE_WORDS) + ")$", re.I)
        # The words a television says at itself between programmes.
        self.catchphrases = re.compile("^(?:" + "|".join(CATCHPHRASE_PHRASES) + r")\b", re.I)
        # A whole turn that takes the last one back: "never mind", "not you".
        self.not_for_me = re.compile(
            r"^(?:(?:oh|hey|no|sorry|okay|ok)[, ]+)?(?:" +
            "|".join(re.escape(phrase) for phrase in NOT_FOR_ME_PHRASES) +
            r")(?:[, ]+(?:please|thanks|thank you|love|dear|mate|folks|guys))?[.!?]*$", re.I)
        # Being called, or asking whether the assistant is awake, is meant for it.
        self.complaints = re.compile(
            r"^(?:(?:hey |(?:mycroft|biflok),? )?(?:(?:are|is) )?(?:you|anybody|anyone|somebody|someone) "
            r"(?:there|awake|listening|out there)|hello+|hi+|still there|did you hear (?:me|that)|"
            r"what(?:'s| is) wrong with you|why (?:aren'?t|are you not) (?:you )?(?:listening|answering))\b",
            re.I)
        # The household speaks these; a transcript in anything else was not meant for us.
        self.languages = frozenset({"en", "da"})
        # A reaction to the room, not to us: an interjection that opens the words, or a
        # swear word anywhere in them. The gate only trusts these on a short turn.
        self.exclamations = re.compile("^(?:" + "|".join(REACTION_WORDS) + r")\b", re.I)
        self.profanity = re.compile(
            r"\b(?:fuck\w*|shit\w*|bitch\w*|bastards?|arse\w*|asshole\w*|crap|bloody|damn\w*|hell)\b", re.I)
        # The verbs that open a command. A turn that starts with one is a request even
        # when it carries no keyword, and a transcript never punctuates it as one.
        self.controls = re.compile(
            r"^(?:please\s+)?(?:turn|switch|toggle|dim|brighten|set|stop|start|lock|unlock|open|close|"
            r"play|pause|resume|unpause|skip|next|previous|mute|unmute|volume|cancel|clear|delete|"
            r"add|remove|remind|wake|find|show|tell|give|make|put|bring|take|raise|lower|increase|"
            r"decrease|check|read|list|send|text|call|research|write|undersøg|lav|skriv|hurtigt)\b", re.I)
        self.short_seconds = 120
        self.challenge_seconds = 300
        # The same words again this soon are somebody trying to be heard, not noise.
        self.repeat_seconds = 180
        if seed:
            self.load_overlay(seed)
        self.base_keywords = tuple(self.keywords)

    def with_config(self, config: RoutingConfig) -> "Catalog":
        # Reuse the read-only workflow overlay across previews. All revision-specific
        # attributes live on the copy, so concurrent previews use independent snapshots.
        catalog = copy(self)
        catalog.config = config
        catalog.keywords = list(self.base_keywords)
        for name, capability in config.capabilities.items():
            for phrase in capability.keyword_phrases:
                catalog.keywords.append((re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", re.I), (name,)))
        words = config.words
        catalog.standalone = extended(self.standalone, words.standalone)
        catalog.exclamations = extended(self.exclamations, words.reactions, suffix=r"(?!\w)")
        catalog.not_for_me = extended(self.not_for_me, words.not_for_me, suffix=r"[.!?]*$")
        catalog.catchphrases = extended(self.catchphrases, words.catchphrases, suffix=r"(?!\w)")
        catalog.aliases = self.aliases + [
            (alias_pattern(alias.heard), alias.spoken.casefold(), 0) for alias in words.aliases
        ]
        return catalog

    def load_overlay(self, seed: dict) -> None:
        intake, fast, followup = seed["intake"], seed["fast"], seed["followup"]
        self.wake = pattern(intake["WAKE_RE"])
        self.bob_wake = pattern(seed["intake_bob"]["WAKE_RE"])
        self.standalone = pattern(intake["STANDALONE"])
        if control := intake.get("CONTROL"):
            self.controls = pattern(control)
        if complaints := intake.get("COMPLAINTS"):
            self.complaints = pattern(complaints)
        if not_for_me := intake.get("NOT_FOR_ME"):
            self.not_for_me = pattern(not_for_me)
        if catchphrases := intake.get("CATCHPHRASES"):
            self.catchphrases = pattern(catchphrases)
        if languages := intake.get("LANGUAGES"):
            self.languages = frozenset(code.split("-")[0].casefold() for code in languages)
        if exclamations := intake.get("EXCLAMATIONS"):
            self.exclamations = pattern(exclamations)
        if profanity := intake.get("PROFANITY"):
            self.profanity = pattern(profanity)
        self.ack = pattern(followup["acknowledgements"])
        self.quantity = pattern(followup["quantityTokens"])
        self.challenge = pattern(followup["challenge"])
        self.short_seconds = seed["followup_windows"]["short_reply_seconds"]
        self.challenge_seconds = seed["followup_windows"]["challenge_seconds"]
        self.repeat_seconds = seed["followup_windows"].get("repeat_seconds", 180)
        self.aliases += [
            (pattern(rule), replacement, 0 if "g" in rule["flags"] else 1)
            for rule, replacement in intake["aliasCorrections"]
        ]
        self.entities = fast["entityAliases"]
        self.people = {user_id: name.casefold() for user_id, name in intake["PERSON_BY_ID"].items()}
        self.door_people = frozenset(name.casefold() for name in fast.get("DOOR_PEOPLE", []))
        self.door_targets = fast.get("DOOR_SCRIPTS", {})
        self.notebooks = fast.get("NOTE_PERSON", {})
        messaging = seed.get("messaging", {})
        self.recipients = messaging.get("ALIAS", {})
        if retraction := messaging.get("RETRACT_TAIL"):
            self.message_retraction = pattern(retraction)
        self.areas = fast["areaLightMap"]
        self.room_aliases = {
            alias.casefold(): room for room, aliases in fast["speakerRoomAliases"].items()
            for alias in (room, *aliases)
        }
        self.speakers = fast.get("speakerMap", {})
        self.group_player = fast.get("WHOLE_HOUSE_ENTITY")
        self.cinema_player = fast.get("CINEMA_ENTITY")
        self.scripts = [
            (pattern(rule["regex"]), rule["entity"], rule["service"], rule.get("anyPosition", False))
            for rule in fast["scriptOverrides"]
        ]
        self.legacy_keywords = [(pattern(rule), tuple(TAG_CAPABILITY.get(tag, tag) for tag in tags))
                                for rule, tags in seed["route"]["KW"]]
