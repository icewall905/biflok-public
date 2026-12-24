"""Resolve what a person said about a time into one instant."""

from datetime import date, datetime, timedelta, timezone
import re
from typing import Any, Mapping, NamedTuple
from zoneinfo import ZoneInfo

# The plan fixes morning, evening and night from preferences; nothing fixes afternoon,
# so it sits at 14:00 in the person's own timezone.
HOURS = {"morning": (8, 0), "evening": (19, 0), "night": (21, 30)}
AFTERNOON = (14, 0)
PREFERENCE_KEYS = {"morning": "morning_time", "evening": "evening_time", "night": "night_time"}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
UNIT = {"minute": "minutes", "minutes": "minutes", "hour": "hours", "hours": "hours",
        "day": "days", "days": "days"}
RELATIVE = re.compile(r"in ([0-9]{1,3}) (minutes?|hours?|days?)")
DAY = re.compile(
    r"(?:(today|tomorrow|tonight|next week)|(?:on )?(" + "|".join(WEEKDAYS) + r"))(?: (?:at )?(.+))?"
)
TIME = re.compile(
    r"(?:at )?([0-9]{1,2})(?::([0-9]{2}))?\s*(am|pm)?|(morning|afternoon|evening|night)"
)


class When(NamedTuple):
    """An instant in UTC and the words Biflok says back to the person."""

    at: datetime
    echo: str


def resolve_when(text_or_iso: str, tz: str | ZoneInfo = "UTC", now: datetime | None = None,
                 prefs: Mapping[str, Any] | None = None) -> When:
    """Resolve spoken or written time to one instant, in UTC, with a short echo.

    ISO datetimes, "in 20 minutes", "tomorrow", weekday names, periods of the day and
    "next week" all resolve against the person's timezone and default hours.
    """
    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    moment = now or datetime.now(timezone.utc)
    moment = (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(zone)
    text = " ".join(str(text_or_iso).replace(",", " ").lower().split()).rstrip(".")
    if match := RELATIVE.fullmatch(text):
        return When(moment.astimezone(timezone.utc) + timedelta(**{UNIT[match[2]]: int(match[1])}),
                    f"in {match[1]} {match[2]}")
    local = _calendar(text, moment, zone, prefs) or _upcoming_time(text, moment, zone, prefs)
    if local is None:
        local = _iso(str(text_or_iso).strip(), zone, prefs)
    if local is None:
        raise ValueError(f"I could not tell when {text_or_iso!r} is")
    return When(local.astimezone(timezone.utc), _echo(local, moment))


def period_times(prefs: Mapping[str, Any] | None) -> dict[str, tuple[int, int]]:
    """Return the person's hour and minute for each part of the day."""
    prefs = prefs or {}
    times = {"afternoon": AFTERNOON}
    for period, default in HOURS.items():
        times[period] = _clock(str(prefs.get(PREFERENCE_KEYS[period]) or "")) or default
    return times


def _clock(text: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"([01]?[0-9]|2[0-3]):([0-5][0-9])", text.strip())
    return (int(match[1]), int(match[2])) if match else None


def _time_of_day(text: str, prefs: Mapping[str, Any] | None) -> tuple[int, int] | None:
    """Read a period of the day or a clock time such as "08:30" or "8 pm"."""
    match = TIME.fullmatch(text)
    if match is None:
        return None
    if period := match[4]:
        return period_times(prefs)[period]
    hour, minute, meridiem = int(match[1]), int(match[2] or 0), match[3]
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    elif hour > 23:
        return None
    return hour, minute


def _wall(day: date, clock: tuple[int, int], zone: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, clock[0], clock[1], tzinfo=zone)


def _calendar(text: str, moment: datetime, zone: ZoneInfo, prefs: Mapping[str, Any] | None) -> datetime | None:
    """Resolve a day word, a weekday or "next week" with an optional time."""
    match = DAY.fullmatch(text)
    if match is None:
        return None
    word, weekday, rest = match.groups()
    clock = _time_of_day(rest, prefs) if rest else None
    if rest and clock is None:
        return None
    if word == "next week":
        start = moment.date() + timedelta(days=7 - moment.weekday())
        return _wall(start, clock or period_times(prefs)["morning"], zone)
    if word == "tonight" and clock is not None and clock[0] < 12:
        clock = (clock[0] + 12, clock[1])  # "tonight at 9" is 21:00
    default = "night" if word == "tonight" else "morning"
    clock = clock or period_times(prefs)[default]
    if weekday:
        ahead = (WEEKDAYS.index(weekday) - moment.weekday()) % 7
        at = _wall(moment.date() + timedelta(days=ahead), clock, zone)
        return at if at > moment else _wall(at.date() + timedelta(days=7), clock, zone)
    at = _wall(moment.date() + timedelta(days=1 if word == "tomorrow" else 0), clock, zone)
    return at if at > moment else _wall(at.date() + timedelta(days=1), clock, zone)


def _upcoming_time(text: str, moment: datetime, zone: ZoneInfo, prefs: Mapping[str, Any] | None) -> datetime | None:
    """Resolve a bare period of the day or clock time to the next one."""
    if (clock := _time_of_day(text, prefs)) is None:
        return None
    at = _wall(moment.date(), clock, zone)
    return at if at > moment else _wall(at.date() + timedelta(days=1), clock, zone)


def _iso(text: str, zone: ZoneInfo, prefs: Mapping[str, Any] | None) -> datetime | None:
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return _wall(date.fromisoformat(text), period_times(prefs)["morning"], zone)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)).astimezone(zone)


def _echo(local: datetime, moment: datetime) -> str:
    days = (local.date() - moment.date()).days
    if days == 0:
        label = "today"
    elif days == 1:
        label = "tomorrow"
    elif days < 7:
        label = local.strftime("%A")
    else:
        label = f"{local:%A} {local.day} {local:%B}"
    return f"{label} at {local:%H:%M}"


# --- How long something stays true -------------------------------------------------------
# A fact such as "no shifts until January" holds until an instant, not at one. Every bound
# below is the first moment the fact no longer holds, in the person's own timezone.

MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december")
MONTH_NAMES = {name: number for number, name in enumerate(MONTHS, 1)} | {
    name[:3]: number for number, name in enumerate(MONTHS, 1)} | {"sept": 9}
MONTH = r"(" + "|".join(sorted(MONTH_NAMES, key=len, reverse=True)) + r")"
ORDINAL = r"([0-9]{1,2})(?:st|nd|rd|th)?"
SPAN = {"day": 1, "days": 1, "week": 7, "weeks": 7}
BOUND = re.compile(
    r"\b(?:until|till|til|through|thru|up to|up until|until the end of|till the end of|"
    r"through the end of|to the end of)\s+(?:the\s+)?([^,.;!?]+)", re.IGNORECASE)
LASTING = re.compile(
    r"\b(?:for the next|for the coming|for another|for)\s+([0-9]{1,3}|a|one|two|three|four)\s+"
    r"(days?|weeks?|months?)\b", re.IGNORECASE)
CURRENT = re.compile(r"\b(?:this|the rest of the|for the rest of the)\s+(week|weekend|month|year)\b",
                     re.IGNORECASE)
WORD_NUMBERS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4}


def _midnight(day: date, zone: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=zone)


def _first_of(year: int, month: int) -> date:
    return date(year + (month - 1) // 12, (month - 1) % 12 + 1, 1)


def _upcoming_month(month: int, today: date) -> int:
    """The year of the next start of ``month``: "until January" said in December is next year."""
    return today.year if month > today.month else today.year + 1


def resolve_until(phrase: str, tz: str | ZoneInfo = "UTC", now: datetime | None = None,
                  *, through: bool = False) -> datetime | None:
    """Resolve the words after "until" to the first instant the fact stops holding, in UTC.

    "January" is the start of the next January; "through January" and "the end of January"
    are its last day's end. A day ("15 January", "Friday", "2027-01-05", "tomorrow") counts
    whole. None when the words name no time this parser knows.
    """
    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    moment = now or datetime.now(timezone.utc)
    moment = (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(zone)
    today = moment.date()
    text = " ".join(str(phrase).lower().replace(",", " ").split()).strip(" .")
    text = re.sub(r"^(?:the|about|around|mid)\s+", "", text)
    end_of = text.startswith("end of ")
    if end_of:
        text = text[len("end of "):].removeprefix("the ")
    through = through or end_of

    def done(day: date) -> datetime:
        return _midnight(day, zone).astimezone(timezone.utc)

    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return done(date.fromisoformat(text) + timedelta(days=1))
    if match := re.fullmatch(MONTH + r"(?: ([0-9]{4}))?", text):
        month = MONTH_NAMES[match[1]]
        year = int(match[2]) if match[2] else _upcoming_month(month, today)
        if through and not match[2] and month == today.month:
            year = today.year
        start = date(year, month, 1)
        return done(_first_of(year, month + 1) if through else start)
    day_month = re.fullmatch(ORDINAL + r"(?: of)? " + MONTH + r"(?: ([0-9]{4}))?", text)
    month_day = re.fullmatch(MONTH + r" " + ORDINAL + r"(?: ([0-9]{4}))?", text)
    if day_month or month_day:
        if day_month:
            number, month, year = int(day_month[1]), MONTH_NAMES[day_month[2]], day_month[3]
        else:
            number, month, year = int(month_day[2]), MONTH_NAMES[month_day[1]], month_day[3]
        try:
            day = date(int(year) if year else today.year, month, number)
            if not year and day < today:
                day = date(today.year + 1, month, number)
        except ValueError:
            return None
        return done(day + timedelta(days=1))
    if text in {"week", "this week", "month", "this month", "year", "this year"}:
        unit = text.removeprefix("this ")
        if unit == "week":
            return done(today + timedelta(days=7 - today.weekday()))
        return done(_first_of(today.year, today.month + 1) if unit == "month" else date(today.year + 1, 1, 1))
    if text in WEEKDAYS:
        return done(today + timedelta(days=(WEEKDAYS.index(text) - today.weekday()) % 7 + 1))
    if text in {"today", "tonight"}:
        return done(today + timedelta(days=1))
    if text == "tomorrow":
        return done(today + timedelta(days=2 if through else 1))
    if text in {"next week", "the weekend", "weekend", "monday next week"}:
        monday = today + timedelta(days=7 - today.weekday())
        return done(monday + timedelta(days=7) if through and text == "next week" else monday)
    if text == "next month":
        following = _first_of(today.year, today.month + 1)
        return done(_first_of(following.year, following.month + 1) if through else following)
    if text in {"next year", "new year", "new year's", "new years", "the new year"}:
        return done(date(today.year + (2 if through and text == "next year" else 1), 1, 1))
    if text in {"christmas", "xmas", "christmas eve"}:
        # Danish Christmas is the 24th; "through Christmas" runs past the 26th.
        year = today.year if today < date(today.year, 12, 24) else today.year + 1
        return done(date(year, 12, 27) if through else date(year, 12, 24))
    if text in {"after christmas", "after new year"}:
        return resolve_until("new year" if "new" in text else "christmas", zone, moment, through=True)
    if match := re.fullmatch(r"(?:in )?([0-9]{1,3}) (days?|weeks?)", text):
        return done(today + timedelta(days=int(match[1]) * SPAN[match[2]]))
    return None


def derive_until(sentence: str, tz: str | ZoneInfo = "UTC", now: datetime | None = None) -> datetime | None:
    """Find how long a stated fact holds from its own words; None when it holds for good.

    "no bakery shifts during the Christmas vacation, which runs until January" ends at the
    start of January; "I'm off sugar for two weeks" in two weeks; "busy this week" on Monday.
    """
    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    moment = now or datetime.now(timezone.utc)
    moment = (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(zone)
    for match in BOUND.finditer(sentence):
        lead = match[0].lower()
        through = lead.startswith(("through", "thru")) or "end of" in lead
        words = match[1].split()
        # "until January (early this year)" or "until Friday when she is back": the time is
        # the first few words, so the longest prefix that reads as a time wins.
        for size in range(min(len(words), 4), 0, -1):
            found = resolve_until(" ".join(words[:size]), zone, moment, through=through)
            if found is not None:
                return found
    if match := LASTING.search(sentence):
        count = WORD_NUMBERS.get(match[1].lower()) or int(match[1])
        unit = match[2].lower().rstrip("s")
        today = moment.date()
        if unit == "month":
            target = _first_of(today.year, today.month + count)
            day = target.replace(day=min(today.day, 28))
        else:
            day = today + timedelta(days=count * (7 if unit == "week" else 1))
        return _midnight(day, zone).astimezone(timezone.utc)
    if match := CURRENT.search(sentence):
        today = moment.date()
        unit = match[1].lower()
        if unit in {"week", "weekend"}:
            day = today + timedelta(days=7 - today.weekday())
        elif unit == "month":
            day = _first_of(today.year, today.month + 1)
        else:
            day = date(today.year + 1, 1, 1)
        return _midnight(day, zone).astimezone(timezone.utc)
    return None
