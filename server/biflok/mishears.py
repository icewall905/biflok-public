"""Put right what speech recognition commonly mishears, before anything reads the words.

A satellite sends a transcript, and the transcriber writes "duck the vacuum" for "dock the
vacuum". The router, the fast paths, the tools and the model all judge a turn by its words, so
the words are corrected once, on the way in. The rules only fire where the rest of the sentence
is plainly a command to the house ("said a timer for ten minutes", "turn on Fennal"), never
inside a message, a reminder or a search, and every correction is kept in the turn's diagnostics.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
import os
import re

# What a person dictates is theirs: nothing after these openings is corrected.
DICTATED = re.compile(
    r"^\W*(?:(?:please|can you|could you|hey|ok(?:ay)?)[ ,]+)*"
    r"(?:remind|remember|note|write|send (?:a |an )?(?:message|mail|email|text)|text|tell|announce|broadcast|say|"
    r"message|call|search|look up|google|play|translate|spell|define)\b", re.I)
LEAD = r"(?P<lead>^\W*(?:(?:please|and|also|then|now|hey|ok(?:ay)?|so|can you|could you|will you)[ ,]+)*)"
NUMBER = r"(?:\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|thirty|forty|fifty|sixty|half)"
LEVEL = r"(?:\d{1,3}\s*(?:%|percent)|max(?:imum)?\b|min(?:imum)?\b|full\b)"
COLOUR = r"(?:red|green|blue|purple|pink|orange|yellow|white|warm white|cold white|cool white|turquoise|cyan)"
FIXTURE = r"(?:lights?|lamps?|night ?lights?|ceiling|tv|telly|vacuum|music|strip|fan)"


@dataclass(frozen=True)
class Rule:
    name: str
    heard: re.Pattern
    said: str | Callable[[re.Match], str]


def rule(name: str, heard: str, said: str | Callable[[re.Match], str]) -> Rule:
    return Rule(name, re.compile(heard, re.I), said)


# The verb at the front of a command.
VERBS = (
    rule("set_timer", LEAD + r"(?:i )?(?:said|sit|sat|says|sent|settle|sets)(?: up)? (?=(?:an?|the|my) (?:[\w'-]+ ){0,4}?"
                             r"(?:timer|alarm)\b)", r"\g<lead>set "),
    rule("set_level", LEAD + r"(?:i )?(?:said|sit|sat|says|sent|sets) (?=(?:the |my )?(?:[\w'\u2019-]+ ){1,6}?"
                             r"(?:to |at )?" + LEVEL + r"|(?:the |my )?(?:[\w'\u2019-]+ ){0,4}?" + FIXTURE + " (?:to )?"
                             + COLOUR + r"\b)", r"\g<lead>set "),
    rule("turn_off", LEAD + r"(?:turn|switch) of (?=(?:the |all |my |every)?[\w'])(?!of the\b)", r"\g<lead>turn off "),
    rule("turn_on", LEAD + r"turn onn\b", r"\g<lead>turn on"),
    rule("turn_verb", LEAD + r"(?:trying|tying|churn|torn|term|tern|during|turning|turned) (?P<way>on|off) "
                             r"(?=(?:the |all |my )?(?:[\w'\u2019-]+ ){0,4}?" + FIXTURE + r"\b)", r"\g<lead>turn \g<way> "),
    rule("turn_on_the_tv", r"^\W*(?:around|turn and|turn in) (?=the (?:tv|telly|lights?|lamps?)\W*$)", "Turn on "),
    rule("dock_vacuum", LEAD + r"(?:duck|duct|doc|docked|dog|dark|dug|talk|knock|stock) (?=(?:the )?(?:vacuum|robot|dreamy|"
                               r"hoover)\b)", r"\g<lead>dock "),
    rule("add_item", LEAD + r"(?:i add|i'd add|and|at|ad|had|adds|edit) (?!(?:add|put|remove|take|what|how|is|are|can)\b)(?=[\w' ]{2,60} (?:to|on|onto) (?:the |my |our )?"
                            r"(?:shopping|grocery|groceries|to-?do)\b)", r"\g<lead>add "),
    rule("remind_me", LEAD + r"(?:add|at|mind|remained|rewind|remind) me (?=to do\b|to (?:call|buy|take|pick|clean|water|"
                             r"feed|empty|check|send|pay|book|wash|bring|get)\b)", r"\g<lead>remind me "),
    rule("buy_item", r"^\W*bye (?=(?:some |more )?(?:milk|eggs|bread|butter|cheese|coffee|bananas|apples|yoghurt|yogurt)\b)",
         "Buy "),
    rule("animal_sound", r"\bwhat sounds? (?:a|does a|do a|an|the) (?P<animal>[\w-]+) (?:make|makes|say)\b",
         r"what sound does a \g<animal> make"),
)

# Names of this house, as the transcriber writes them. Only read inside a command.
VACUUM_HEARD = r"(?:juicy|dreaming|dream me|dreamer|dreamies|stewsie|susie|jimmy|creamy|tree me|drew me|dreary)"
NAMES = (
    rule("dreamy_home", LEAD + r"(?:sends?|sent|tell|bring|take) " + VACUUM_HEARD + r" (?P<way>home|back|to (?:the )?dock|to base)\b",
         r"\g<lead>send Dreamy \g<way>"),
    rule("dreamy", LEAD + r"(?P<verb>start|stop|pause|dock|run) " + VACUUM_HEARD
         + r"\b(?=\W*$| in the \w+(?: \w+)?\W*$)", r"\g<lead>\g<verb> Dreamy"),
    rule("lights", r"(?P<room>\b(?:the|kitchen|bedroom|bathroom|office|hallway|living room|kids'? room|ceiling|all) )"
                   r"(?:likes|lies|rights|whites|flights|lites|lightss|lice)\b", r"\g<room>lights"),
    rule("night_light", r"\bnights (?=lights?\b)", "night "),
    rule("kids_night_light", r"\b(?:(?:the )?microphone that )?the kids'? ?(?:ipads?|eyelids|night life)"
                             r"(?: (?:are|is|at|to))? (?=" + LEVEL + ")", "set the kids' night light to "),
    rule("kids_room_light", r"\b(?:the )?(?:kids'? from|kids? ruin|kiss room|kids'? rum) (?=(?:ceiling |sealing )?lights?\b)",
         "the kids room "),
    rule("ceiling", r"\bsealing (?=(?:light|lamp)s?\b)", "ceiling "),
    rule("living_room", r"\b(?:leaving room|live in room|liver room|livingroom)\b", "living room"),
    rule("bedroom", r"\b(?:bad room|bed rum|bedrom|bread room)\b", "bedroom"),
    rule("hallway", r"\b(?:haul way|hole way|whole way|half way)(?= (?:light|lamp)s?\b)", "hallway"),
    rule("kitchen", r"\b(?:catching|kitsch and|pitch in|kittchen|kit chen)(?= (?:light|lamp|ceiling)s?\b)", "kitchen"),
    rule("office", r"\b(?:off us|off ice|officers?|awfuls?)(?= (?:light|lamp|ceiling)s?\b)", "office"),
    rule("food_zone", r"\b(?:foot zone|food's own|foods on|boot zone)\b", "food zone"),
    rule("cinema", r"\b(?P<verb>(?:turn|switch) (?:on |off )?(?:the )?)(?:cinnamon|synonym|send 'em a)\b", r"\g<verb>cinema"),
)



@lru_cache(maxsize=4)
def own_names(setting: str) -> tuple[Rule, ...]:
    """The rules for a home's own lamp names, from ``BIFLOK_MISHEARD_NAMES``: the name, and what
    the transcriber writes for it ("Fennel=funnel|final; Otto=auto"). Such a word may be any
    ordinary word, so it counts only before "lamp" or "light", or where a command may end."""
    rules = []
    for entry in setting.split(";"):
        name, _, heard = entry.partition("=")
        words = "|".join(re.escape(word.strip()) for word in heard.split("|") if word.strip())
        if name.strip() and words:
            rules.append(rule("own_name", rf"\b(?:the )?(?:{words})(?: (?=lamp|(?:night |bed )?light)|(?=\W*(?:$|to\b|at\b|on\b|off\b|and\b|,)))",
                              lambda match, name=name.strip(): f"{name} " if match[0].endswith(" ") else name))
    return tuple(rules)


# A command to the house, which is where a name of the house may be put right.
COMMAND = re.compile(
    r"^\W*(?:(?:please|and|also|then|now|hey|ok(?:ay)?|so|can you|could you|will you|let's)[ ,]+)*"
    r"(?:turn|switch|set|dim|brighten|make|put|power|shut|start|stop|pause|dock|send|run|lower|raise|"
    r"is|are|take|bring)\b", re.I)
SETTING = re.compile(LEVEL + r"|\b(?:lights?|lamps?|vacuum)\b|\b(?:on|off)\W*$", re.I)

# "a timer for what 12 minutes", "a timer for like ten minutes".
STUTTER = re.compile(r"\b(?P<kept>timer(?: for)?|for) (?:what|like|uh|um|er|about uh)[ ,]+(?=" + NUMBER + r"\b)", re.I)

ON_OFF_TARGET = re.compile(
    LEAD + r"(?P<verb>(?:turn|switch) (?:on|off)|set|dim|brighten) (?P<the>the )?(?P<name>[a-z]{5,})"
    r"(?P<rest>(?: (?:lamp|light))?(?: (?:to|at) .+)?\W*)$", re.I)
CLOSE_ENOUGH = .75
# Words of lamp names that are ordinary words: only a name of its own is worth guessing at.
ORDINARY = frozenset(
    "light lights lamp lamps room living kitchen bedroom bathroom hallway office floor ceiling table night strip "
    "couch corner candle front default group assistant speaker screen sensor status music volume heating heater "
    "vacuum alarm timer brightness everything color colour television projector cinema radio".split())


def near_name(word: str, names: Iterable[str]) -> str | None:
    """The one proper name of the house this word is a near miss for, if there is exactly one."""
    heard = word.casefold()
    own = {token for name in names for token in re.findall(r"[^\W\d_]{5,}", name)
           if token.casefold() not in ORDINARY}
    if heard in ORDINARY or heard in {token.casefold() for token in own}:
        return None
    close = {token.casefold(): token for token in own
             if token[0].casefold() == heard[0] and abs(len(token) - len(heard)) <= 2
             and SequenceMatcher(None, heard, token.casefold()).ratio() >= CLOSE_ENOUGH}
    return next(iter(close.values())) if len(close) == 1 else None


def correct(text: str, names: Iterable[str] = ()) -> tuple[str, list[str]]:
    """The words as they were most likely said, and the rules that changed them.

    ``names`` are the house's own lamp names: "turn on Fennal" is a near miss for one of them.
    """
    if DICTATED.match(text) and not re.match(r"^\W*tell \w+ (?:home|back)\W*$", text, re.I):
        return text, []
    fixed, applied = text, []

    def apply(rules: Iterable[Rule]) -> None:
        nonlocal fixed
        for item in rules:
            changed = item.heard.sub(item.said, fixed)
            if changed.casefold() != fixed.casefold():
                fixed = changed
                applied.append(item.name)

    apply(VERBS)
    apply(NAMES[:2])
    if COMMAND.match(fixed) or SETTING.search(fixed):
        apply(own_names(os.environ.get("BIFLOK_MISHEARD_NAMES", "")))
        apply(NAMES[2:])
    if (cleaned := STUTTER.sub(r"\g<kept> ", fixed)) != fixed:
        fixed = cleaned
        applied.append("stutter")
    if (match := ON_OFF_TARGET.match(fixed)) and (name := near_name(match["name"], names)):
        fixed = f"{match['lead']}{match['verb']} {match['the'] or ''}{name}{match['rest']}"
        applied.append("near_name")
    if not applied:
        return text, []
    fixed = " ".join(fixed.split())
    return fixed[:1].upper() + fixed[1:], applied
