"""Recurrence rules for standing reminders and watches."""

from datetime import datetime, timezone
import re
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

from .timeparse import period_times

WEEKDAY_CODES = {"MO": "Monday", "TU": "Tuesday", "WE": "Wednesday", "TH": "Thursday",
                 "FR": "Friday", "SA": "Saturday", "SU": "Sunday"}
WEEKDAY_NAMES = {name.lower(): code for code, name in WEEKDAY_CODES.items()}
FREQUENCY = {"hour": "HOURLY", "hours": "HOURLY", "day": "DAILY", "days": "DAILY",
             "week": "WEEKLY", "weeks": "WEEKLY", "month": "MONTHLY", "months": "MONTHLY"}
INTERVAL = re.compile(r"(?:every |each )?([0-9]{1,2}) (hours?|days?|weeks?|months?)")
DAY = re.compile(r"(?:every |each )?(" + "|".join(WEEKDAY_NAMES) + r")(?: (morning|afternoon|evening|night))?")
PERIOD = re.compile(r"(?:every |each )?(morning|afternoon|evening|night)")


def next_after(rrule_str: str, dtstart: datetime, tz: str | ZoneInfo = "UTC",
               after: datetime | None = None) -> datetime | None:
    """Return the first occurrence after a moment, in UTC, or None when the rule ends."""
    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    start = (dtstart if dtstart.tzinfo else dtstart.replace(tzinfo=zone)).astimezone(zone)
    threshold = after or datetime.now(timezone.utc)
    threshold = (threshold if threshold.tzinfo else threshold.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    start_utc = start.astimezone(timezone.utc)
    local_threshold = threshold.astimezone(zone)
    # dateutil compares local clock readings. Across the fall-back hour a later local
    # reading can be an earlier instant. An explicitly offset start can also be fold 1.
    seek = min(local_threshold, start) if threshold < start_utc else local_threshold
    rule = rrulestr(f"RRULE:{_bare(rrule_str)}", dtstart=start)
    for found in rule.xafter(seek, inc=True):
        occurrence = start_utc if found == start else found.astimezone(timezone.utc)
        if occurrence > threshold and occurrence >= start_utc:
            return occurrence
    return None


MIN_MINUTES = 15


def check_frequency(rrule_str: str | None) -> str | None:
    """Refuse rules that repeat more often than every 15 minutes; nothing here is that urgent."""
    if rrule_str is None:
        return None
    rule = parse(rrule_str)
    interval = int(rule.get("INTERVAL", "1")) if rule.get("INTERVAL", "1").isdigit() else 0
    if rule.get("FREQ") == "SECONDLY" or (rule.get("FREQ") == "MINUTELY" and interval < MIN_MINUTES):
        raise ValueError(f"A schedule can repeat at most every {MIN_MINUTES} minutes")
    return rrule_str


def _bare(rrule_str: str) -> str:
    """Strip an RRULE prefix so both stored forms can be used."""
    return str(rrule_str).strip().upper().removeprefix("RRULE:")


def parse(rrule_str: str) -> dict[str, str]:
    """Split a rule such as "FREQ=WEEKLY;BYDAY=TH" into its parts."""
    parts = {}
    for part in _bare(rrule_str).split(";"):
        key, _, value = part.partition("=")
        if key and value:
            parts[key.strip()] = value.strip()
    return parts


def describe(rrule_str: str) -> str:
    """Say a rule in plain English, such as "every Thursday at 08:00"."""
    rule = parse(rrule_str)
    interval = int(rule.get("INTERVAL", 1))
    frequency = rule.get("FREQ", "")
    at = _at(rule)
    match frequency:
        case "MINUTELY" if interval == 1:
            return f"every minute{at}"
        case "MINUTELY":
            return f"every {interval} minutes{at}"
        case "HOURLY" if interval == 1:
            return f"every hour{at}"
        case "HOURLY":
            return f"every {interval} hours{at}"
        case "DAILY" if interval == 1:
            return f"every day{at}"
        case "DAILY":
            return f"every {interval} days{at}"
        case "WEEKLY":
            return _weekly(rule, interval, at)
        case "MONTHLY":
            return _monthly(rule, interval, at)
        case "YEARLY" if interval == 1:
            return f"every year{at}"
        case "YEARLY":
            return f"every {interval} years{at}"
        case _:
            return "on a repeating schedule"


def from_phrase(phrase: str, prefs: Mapping[str, Any] | None = None) -> str:
    """Turn a spoken recurrence into an RRULE string."""
    text = " ".join(str(phrase).replace(",", " ").lower().split()).rstrip(".")
    times = period_times(prefs)
    if text in {"every hour", "hourly"}:
        return "FREQ=HOURLY"
    if match := INTERVAL.fullmatch(text):
        return f"FREQ={FREQUENCY[match[2]]};INTERVAL={int(match[1])}"
    if text in {"weekdays", "every weekday", "every week day"}:
        return "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    if text in {"first of the month", "the first of the month", "every first of the month"}:
        return "FREQ=MONTHLY;BYMONTHDAY=1"
    if match := DAY.fullmatch(text):
        return f"FREQ=WEEKLY;BYDAY={WEEKDAY_NAMES[match[1]]}{_time_rule(match[2], times)}"
    if match := PERIOD.fullmatch(text):
        return f"FREQ=DAILY{_time_rule(match[1], times)}"
    if text in {"every day", "daily"}:
        return "FREQ=DAILY"
    raise ValueError(f"I could not tell how often {phrase!r} repeats")


def _at(rule: Mapping[str, str]) -> str:
    """Name the time of day a rule falls on, when it carries one."""
    if "BYHOUR" not in rule:
        return ""
    return f" at {int(rule['BYHOUR']):02d}:{int(rule.get('BYMINUTE', 0)):02d}"


def _time_rule(period: str | None, times: Mapping[str, tuple[int, int]]) -> str:
    if period is None:
        return ""
    hour, minute = times[period]
    return f";BYHOUR={hour};BYMINUTE={minute}"


def _weekly(rule: Mapping[str, str], interval: int, at: str) -> str:
    days = [WEEKDAY_CODES[code] for code in rule.get("BYDAY", "").split(",") if code in WEEKDAY_CODES]
    if set(days) == {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday"}:
        return f"weekdays{at}" if interval == 1 else f"every {interval} weeks on weekdays{at}"
    if len(days) > 1:
        names = ", ".join(days[:-1]) + f" and {days[-1]}"
    else:
        names = days[0] if days else None
    if names is None:
        return f"every week{at}" if interval == 1 else f"every {interval} weeks{at}"
    if interval > 1:
        return f"every {interval} weeks on {names}{at}"
    return f"every {names}{at}"


def _monthly(rule: Mapping[str, str], interval: int, at: str) -> str:
    days = [int(day) for day in rule.get("BYMONTHDAY", "").split(",") if day.lstrip("-").isdigit()]
    if days == [1]:
        month = "first of the month"
    elif days:
        month = f"the {', '.join(_ordinal(day) for day in days)} of the month"
    else:
        return f"every month{at}" if interval == 1 else f"every {interval} months{at}"
    return f"{month}{at}" if interval == 1 else f"every {interval} months on {month}{at}"


def _ordinal(number: int) -> str:
    if 10 <= number % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"
