"""What a turn's wording says about the past it points back at."""

from datetime import date, datetime, timedelta, timezone
import re
from typing import NamedTuple
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Copenhagen")
MAX_KEYWORDS = 8
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DANISH_WEEKDAYS = ("mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag")


class Window(NamedTuple):
    """A half-open span of past time: from ``start`` up to, not including, ``end``."""

    start: datetime
    end: datetime


class Cues(NamedTuple):
    """What a turn points back at: whether it does, to when, and about what."""

    referential: bool
    temporal: Window | None
    keywords: list[str]


# One place to tune: any match makes the turn referential. English first, then Danish.
# "the plan" and "that guy" are there as definite references with no antecedent.
REFERENTIAL_CUES = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bremember\b",
    r"\brecall\b",
    r"\blast time\b",
    r"\bearlier\b",
    r"\bbefore\b",
    r"\bagain\b",
    r"\byou said\b",
    r"\byou told\b",
    r"\bwe talked\b",
    r"\bwe discussed\b",
    r"\bwe spoke\b",
    r"\bthat (thing|one|film|movie|song|recipe|place)\b",
    r"\bwhat was\b",
    r"\bwhat did we\b",
    r"\bthe other day\b",
    r"\byesterday\b",
    r"\blast (week|night|month)\b",
    r"\bthe (plan|thing|appointment|film|movie|song|recipe|place)\b",
    r"\bthat (guy|man|woman|bloke)\b",
    r"\bhusker du\b",
    r"\bkan du huske\b",
    r"\bsidst\b",
    r"\bsidste\b",
    r"\bforrige\b",
    r"\bi går\b",
    r"\bigår\b",
    r"\bforleden\b",
    r"\bdu sagde\b",
    r"\bdu fortalte\b",
    r"\bvi snakkede\b",
    r"\bvi talte\b",
    r"\bhvad var det\b",
    r"\bhvad hed\b",
    r"\bhvad lavede (vi|du)\b",
    r"\bigen\b",
    r"\btidligere\b",
    r"\bden der\b",
    r"\bdet der\b",
    r"\bham der\b",
))

# The first phrase that matches sets the window, so the day parts and the weeks are
# tried before the plain days. The night runs from 18:00 to 06:00, covering both an
# evening and the small hours after it.
TEMPORAL_PHRASES = (
    (re.compile(r"\b(this morning|i morges|her til morgen)\b", re.IGNORECASE), "morning"),
    (re.compile(r"\b(last night|i aftes|i går aftes|i nat)\b", re.IGNORECASE), "night"),
    (re.compile(r"\b(last week|i sidste uge|sidste uge)\b", re.IGNORECASE), "last_week"),
    (re.compile(r"\b(last month|i sidste måned|sidste måned)\b", re.IGNORECASE), "last_month"),
    (re.compile(r"\b(yesterday|i går|igår)\b", re.IGNORECASE), "yesterday"),
    (re.compile(r"\b(today|i dag)\b", re.IGNORECASE), "today"),
)
# Danish says "i mandags" for the Monday that has passed, never for today, and "på
# mandag" for the one to come. A weekday named without either has no window to give
# when it points forward, because recall only looks back.
DANISH_WEEKDAY = re.compile(r"\bi (" + "|".join(DANISH_WEEKDAYS) + r")s\b", re.IGNORECASE)
PASSED_WEEKDAY = re.compile(r"\blast\s+(?:" + "|".join(WEEKDAYS) + r")\b", re.IGNORECASE)
FUTURE_WEEKDAY = re.compile(
    r"\b(?:next|coming|upcoming|for)\s+(?:" + "|".join(WEEKDAYS) + r")\b"
    r"|\b(?:på|om)\s+(?:" + "|".join(DANISH_WEEKDAYS) + r")\b",
    re.IGNORECASE,
)
WEEKDAY = re.compile(r"\b(" + "|".join(WEEKDAYS + DANISH_WEEKDAYS) + r")\b", re.IGNORECASE)
# A weekday is never a keyword: the window already says when.
CALENDAR_WORDS = frozenset(
    WEEKDAYS + DANISH_WEEKDAYS + tuple(f"{day}s" for day in DANISH_WEEKDAYS))

TOKEN = re.compile(r"\d[\w]*|[^\W\d_]+")
ENGLISH_STOPWORDS = frozenset({
    "a", "about", "actually", "add", "after", "again", "ago", "all", "alright",
    "also", "always", "am", "an", "and", "any", "anything", "are", "around",
    "as", "at", "back", "be", "been", "before", "being", "both", "but",
    "by", "call", "can", "check", "close", "could", "day", "days", "did",
    "discuss", "discussed", "do", "does", "doing", "done", "down", "during", "each",
    "earlier", "either", "else", "even", "ever", "every", "few", "find", "for",
    "from", "get", "gets", "getting", "give", "go", "goes", "going", "good",
    "got", "guy", "guys", "had", "has", "have", "having", "he", "hello",
    "her", "here", "hers", "hey", "hi", "him", "his", "how", "i",
    "if", "in", "into", "is", "it", "its", "just", "know", "last",
    "later", "like", "look", "made", "make", "man", "many", "maybe", "me",
    "men", "mention", "mentioned", "might", "mind", "mine", "month", "more", "morning",
    "most", "much", "must", "my", "name", "names", "never", "next", "night",
    "no", "nor", "not", "now", "of", "off", "ok", "okay", "on",
    "once", "one", "only", "open", "or", "other", "our", "ours", "out",
    "over", "own", "pause", "play", "please", "previous", "quite", "rather", "really",
    "recall", "remember", "remind", "said", "same", "say", "says", "see", "seem",
    "send", "set", "she", "should", "show", "since", "skip", "snooze", "so",
    "some", "something", "speak", "spoke", "start", "still", "stop", "such", "take",
    "talk", "talked", "talking", "tell", "than", "thank", "thanks", "that", "the",
    "their", "theirs", "them", "then", "there", "these", "they", "thing", "things",
    "think", "this", "those", "though", "through", "time", "to", "today", "told",
    "too", "turn", "under", "until", "up", "us", "use", "very", "want",
    "wants", "was", "watch", "watched", "way", "we", "week", "well", "were",
    "what", "when", "where", "whether", "which", "while", "who", "whom", "why",
    "will", "with", "woman", "women", "would", "yeah", "yes", "yesterday", "yet",
    "you", "your", "yours",
})
DANISH_STOPWORDS = frozenset({
    "ad", "af", "aftes", "aldrig", "alle", "alt", "altså", "andet", "andre",
    "at", "bare", "begge", "blev", "blevet", "blive", "bliver", "da", "dag",
    "de", "dem", "den", "denne", "der", "deres", "derfor", "det", "dette",
    "dig", "din", "dine", "disse", "dit", "dog", "du", "efter", "eller",
    "ellers", "en", "end", "er", "et", "faktisk", "farvel", "fik", "fire",
    "flere", "for", "fordi", "forleden", "forrige", "fortalte", "fortælle", "fra", "få",
    "får", "før", "gerne", "giv", "godaften", "godmorgen", "godt", "går", "halløj",
    "ham", "han", "hans", "har", "havde", "have", "hed", "hedder", "hej",
    "hende", "hendes", "hent", "her", "hos", "hun", "huske", "husker", "hvad",
    "hvem", "hvilken", "hvis", "hvor", "hvordan", "hvorfor", "i", "igen", "igår",
    "ikke", "ind", "ja", "jeg", "jer", "jeres", "jo", "kald", "kan",
    "kom", "komme", "kommer", "kun", "kunne", "lav", "lave", "lavede", "lige",
    "luk", "læg", "man", "mange", "med", "meget", "mene", "men", "mens",
    "mente", "mig", "min", "mine", "mit", "mod", "morgen", "morges", "må",
    "måned", "måske", "nat", "ned", "nej", "nogen", "noget", "nogle", "nok",
    "nu", "når", "og", "også", "om", "op", "os", "over", "på",
    "ringe", "sagde", "se", "selv", "send", "ser", "ses", "sidst", "sidste",
    "sig", "sige", "siger", "sin", "sine", "sit", "skal", "skulle", "sluk",
    "snakke", "snakkede", "snakker", "som", "spil", "start", "stop", "stor", "store",
    "synes", "så", "sådan", "sæt", "tag", "tage", "tak", "tale", "talte",
    "tid", "tidligere", "til", "to", "tre", "tror", "tænd", "ud", "uge",
    "under", "var", "ved", "vi", "via", "vil", "ville", "vis", "være",
    "været", "åbn",
})
STOPWORDS = ENGLISH_STOPWORDS | DANISH_STOPWORDS


def analyze(text: str, now: datetime | None = None) -> Cues:
    """Read one turn for a reference to the past, a window it falls in, and its keywords.

    The window is built from Copenhagen calendar days and returned as UTC instants;
    ``now`` defaults to the current time and a naive one is read as UTC.
    """
    content = " ".join(str(text or "").split())
    moment = now or datetime.now(timezone.utc)
    moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return Cues(
        referential=any(pattern.search(content) for pattern in REFERENTIAL_CUES),
        temporal=_window(content, moment.astimezone(ZONE).date()),
        keywords=_keywords(content),
    )


def _window(text: str, today: date) -> Window | None:
    for pattern, phrase in TEMPORAL_PHRASES:
        if pattern.search(text):
            return _phrase_window(phrase, today)
    if FUTURE_WEEKDAY.search(text):
        return None
    if match := DANISH_WEEKDAY.search(text):
        return _day_window(_recent(today, match[1], passed_only=True))
    if match := WEEKDAY.search(text):
        return _day_window(_recent(today, match[1], passed_only=bool(PASSED_WEEKDAY.search(text))))
    return None


def _phrase_window(phrase: str, today: date) -> Window:
    if phrase == "morning":
        return _span(_local(today, 0), _local(today, 12))
    if phrase == "night":
        return _span(_local(today - timedelta(days=1), 18), _local(today, 6))
    if phrase == "last_week":
        monday = today - timedelta(days=today.weekday() + 7)
        return _span(_local(monday, 0), _local(monday + timedelta(days=7), 0))
    if phrase == "last_month":
        first = today.replace(day=1)
        earlier = (first - timedelta(days=1)).replace(day=1)
        return _span(_local(earlier, 0), _local(first, 0))
    if phrase == "yesterday":
        return _day_window(today - timedelta(days=1))
    return _day_window(today)


def _recent(today: date, name: str, passed_only: bool) -> date:
    """The latest day with that weekday, or the week before it when it is today."""
    word = name.lower()
    weekdays = DANISH_WEEKDAYS if word in DANISH_WEEKDAYS else WEEKDAYS
    back = (today.weekday() - weekdays.index(word)) % 7
    if passed_only and back == 0:
        back = 7
    return today - timedelta(days=back)


def _day_window(day: date) -> Window:
    return _span(_local(day, 0), _local(day + timedelta(days=1), 0))


def _local(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=ZONE)


def _span(start: datetime, end: datetime) -> Window:
    return Window(start.astimezone(timezone.utc), end.astimezone(timezone.utc))


def _keywords(text: str) -> list[str]:
    """Content words, names and numbers from a turn, lowercased, at most eight.

    Numbers and names always survive a sentence, because a year or a person is what
    recall has to match on; a name reads as capitalised anywhere but a sentence start.
    """
    kept: list[str] = []
    previous = 0
    for match in TOKEN.finditer(text):
        word = match[0]
        gap = text[previous:match.start()]
        previous = match.end()
        opening = match.start() == 0 or gap.rstrip()[-1:] in {".", "!", "?", ":"}
        lower = word.lower()
        if lower in CALENDAR_WORDS:
            continue
        named = word[:1].isupper() and not opening
        if not (word[:1].isdigit() or named) and (len(lower) < 2 or lower in STOPWORDS):
            continue
        if lower not in kept:
            kept.append(lower)
        if len(kept) == MAX_KEYWORDS:
            break
    return kept
