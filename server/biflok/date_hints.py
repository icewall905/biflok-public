"""Computed date facts for a turn that names a holiday or a date.

A model counts days badly: on Saturday 19 December 2026 it said Christmas Eve was
"tomorrow" (turn 1589). When the turn, or the conversation it follows, names a holiday
or an explicit date, the turn context gets one line saying which weekday that date
falls on and how many days away it is, counted here from the household's own calendar.

The holiday table is Danish, as the household is: "Christmas" there is Christmas Eve
(juleaften) as well as Christmas Day, and the Easter holidays move with Easter.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_FACTS = 4
# Only the last few messages: a date the conversation has moved on from is not repeated.
HISTORY_MESSAGES = 4
MAX_TEXT = 4000

MONTHS = {
    "january": 1, "jan": 1, "januar": 1,
    "february": 2, "feb": 2, "februar": 2,
    "march": 3, "mar": 3, "marts": 3,
    "april": 4, "apr": 4,
    "may": 5, "maj": 5,
    "june": 6, "jun": 6, "juni": 6,
    "july": 7, "jul": 7, "juli": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "oktober": 10, "okt": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
    "eighth": 8, "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13,
    "fourteenth": 14, "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18,
    "nineteenth": 19, "twentieth": 20, "twenty-first": 21, "twenty-second": 22, "twenty-third": 23,
    "twenty-fourth": 24, "twenty-fifth": 25, "twenty-sixth": 26, "twenty-seventh": 27,
    "twenty-eighth": 28, "twenty-ninth": 29, "thirtieth": 30, "thirty-first": 31,
}


def easter(year: int) -> date:
    """Easter Sunday in the Gregorian calendar (the anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741 - the algorithm's own name
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def fixed(month: int, day: int) -> Callable[[int], date]:
    return lambda year: date(year, month, day)


def from_easter(days: int) -> Callable[[int], date]:
    return lambda year: easter(year) + timedelta(days=days)


# (Danish name, when it falls in a year, the words that name it). "Christmas" alone names
# both juleaften and juledag, so a question about it hears both days.
HOLIDAYS: tuple[tuple[str, Callable[[int], date], tuple[str, ...]], ...] = (
    ("fastelavn", from_easter(-49), (r"fastelavn\w*", r"shrovetide", r"shrove sunday")),
    ("skærtorsdag", from_easter(-3), (r"skærtorsdag", r"maundy thursday")),
    ("langfredag", from_easter(-2), (r"langfredag", r"good friday")),
    ("påskedag", from_easter(0), (r"påske(?:dag|n)?", r"easter(?! monday)(?: sunday| day)?")),
    ("2. påskedag", from_easter(1), (r"(?:2\.|anden) påskedag", r"easter monday")),
    ("Kristi himmelfartsdag", from_easter(39), (r"kristi himmelfart\w*", r"ascension(?: day)?")),
    ("pinsedag", from_easter(49), (r"pinse(?:dag|n)?", r"pentecost", r"whitsun(?:day)?")),
    ("2. pinsedag", from_easter(50), (r"(?:2\.|anden) pinsedag", r"whit monday")),
    ("grundlovsdag", fixed(6, 5), (r"grundlovsdag", r"constitution day")),
    ("sankthansaften", fixed(6, 23), (r"sankt ?hans\w*", r"st\.? john'?s eve", r"midsummer(?: eve)?")),
    ("juleaften", fixed(12, 24), (r"juleaften", r"christmas eve", r"xmas eve", r"christmas(?! day)",
                                   r"xmas(?! day)", r"julen")),
    ("juledag", fixed(12, 25), (r"(?:1\.|første) juledag", r"juledag", r"christmas(?! eve)",
                                 r"xmas(?! eve)", r"julen")),
    ("2. juledag", fixed(12, 26), (r"(?:2\.|anden) juledag", r"boxing day", r"second (?:day of )?christmas")),
    ("nytårsaften", fixed(12, 31), (r"nytårsaften", r"new year'?s eve")),
    ("nytårsdag", fixed(1, 1), (r"nytårsdag", r"new year'?s day", r"new year(?!'?s eve)", r"nytår(?!saften)")),
)
PATTERNS = [(name, when, re.compile(r"(?<![\w-])(?:" + "|".join(words) + r")(?![\w-])", re.IGNORECASE))
            for name, when, words in HOLIDAYS]
# "2. juledag" names the second day; the plain juledag pattern must not also count it.
SECOND_DAY = re.compile(r"(?:2\.|anden) (?:jule|påske|pinse)dag", re.IGNORECASE)

MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
DAY = r"(\d{1,2})(?:st|nd|rd|th|\.)?"
WORD_DAY = "|".join(sorted(ORDINALS, key=len, reverse=True))
YEAR = r"(?:,?\s+(\d{4}))?"
DAY_MONTH = re.compile(rf"(?<!\w)(?:{DAY}|({WORD_DAY}))\s+(?:of\s+)?({MONTH})\b\.?{YEAR}", re.IGNORECASE)
MONTH_DAY = re.compile(rf"(?<!\w)({MONTH})\.?\s+(?:the\s+)?(?:{DAY}|({WORD_DAY}))(?!\d){YEAR}", re.IGNORECASE)
ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
# Only with a year: "3/4 cup" and "2.5 kg" are not dates.
NUMERIC = re.compile(r"(?<![\d/.])(\d{1,2})[/.](\d{1,2})[/.](\d{4})(?![\d/.])")


def _day(digits: str | None, word: str | None) -> int | None:
    if digits:
        return int(digits)
    return ORDINALS.get(word.casefold()) if word else None


def _date(year: int | None, month: int, day: int | None, today: date) -> date | None:
    """The date named, in the year given or else the next time it comes round."""
    if day is None:
        return None
    try:
        if year is not None:
            return date(year, month, day)
        found = date(today.year, month, day)
        return found if found >= today else date(today.year + 1, month, day)
    except ValueError:
        return None


def explicit_dates(text: str, today: date) -> list[date]:
    found: list[tuple[int, date]] = []

    def keep(position: int, value: date | None) -> None:
        if value is not None:
            found.append((position, value))

    for match in DAY_MONTH.finditer(text):
        keep(match.start(), _date(int(match[4]) if match[4] else None, MONTHS[match[3].casefold()],
                                  _day(match[1], match[2]), today))
    for match in MONTH_DAY.finditer(text):
        keep(match.start(), _date(int(match[4]) if match[4] else None, MONTHS[match[1].casefold()],
                                  _day(match[2], match[3]), today))
    for match in ISO.finditer(text):
        keep(match.start(), _date(int(match[1]), int(match[2]), int(match[3]), today))
    for match in NUMERIC.finditer(text):
        # Day before month, as Danes write it: 24/12 or 24.12.2026.
        if 1 <= int(match[2]) <= 12:
            keep(match.start(), _date(int(match[3]), int(match[2]), int(match[1]), today))
    return [value for _, value in sorted(found, key=lambda item: item[0])]


def holidays(text: str, today: date) -> list[tuple[date, str]]:
    found: list[tuple[int, date, str]] = []
    seconds = {match.start() for match in SECOND_DAY.finditer(text)}
    for name, when, pattern in PATTERNS:
        for match in pattern.finditer(text):
            # "2. juledag" names the second day only, not juledag as well.
            if name in {"juledag", "påskedag", "pinsedag"} and any(
                    start < match.start() <= start + 7 for start in seconds):
                continue
            day = when(today.year)
            if day < today:
                day = when(today.year + 1)
            found.append((match.start(), day, name))
            break
    return [(day, name) for _, day, name in sorted(found, key=lambda item: (item[1], item[0]))]


def distance(days: int) -> str:
    if days == 0:
        return "is today"
    if days == 1:
        return "is tomorrow"
    if days == -1:
        return "was yesterday"
    return f"is in {days} days" if days > 0 else f"was {-days} days ago"


def facts(texts: Iterable[str], today: date, *, named_days: bool = True) -> list[str]:
    named: dict[date, str | None] = {}
    for text in texts:
        text = (text or "")[:MAX_TEXT]
        for day, name in holidays(text, today) if named_days else ():
            named[day] = named.get(day) or name
        for day in explicit_dates(text, today):
            named.setdefault(day, None)
    lines = []
    for day in sorted(named)[:MAX_FACTS]:
        label = f"{day:%A} {day.day} {day:%B %Y}" + (f" ({named[day]})" if named[day] else "")
        lines.append(f"{label} {distance((day - today).days)}")
    return lines


def local_today(zone: str | None, now: datetime | None = None) -> date:
    try:
        tz = ZoneInfo(zone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo("UTC")
    return (now or datetime.now(timezone.utc)).astimezone(tz).date()


def country(region: str | None) -> str:
    """The country of a BCP 47 region such as en-DK; Denmark when it names none."""
    return (region or "").rpartition("-")[2].upper() if "-" in (region or "") else "DK"


def line(text: str, history: Iterable[str] = (), zone: str | None = None, *,
         region: str | None = None, now: datetime | None = None) -> str:
    """The date facts line for this turn, or "" when nothing in it names a date.

    The holiday table is Denmark's, so another country hears only the dates it names.
    """
    today = local_today(zone, now)
    recent = list(history)[-HISTORY_MESSAGES:]
    found = facts([text, *recent], today, named_days=country(region) == "DK")
    if not found:
        return ""
    return (f"Date facts (computed from today, {today:%A} {today.day} {today:%B %Y}): "
            + "; ".join(found) + ". Use these instead of counting days yourself.")
