"""Parse schedule proposals without resolving a timezone or creating a job."""

import re
from decimal import Decimal

NUMBERS = dict(zip(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split(),
    range(20),
))
TENS = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))
NUMBER = (r"[0-9]{1,6}(?:\.[0-9]{1,3})?|a|an|" + "|".join(NUMBERS) +
          "|(?:" + "|".join(TENS) + r")(?:[ -](?:one|two|three|four|five|six|seven|eight|nine))?")
UNITS = r"hours?|hrs?|minutes?|mins?|seconds?|secs?"
# "10 minutes", "10min" and "a 10-minute timer".
DURATION = re.compile(rf"\b({NUMBER})[\s-]*({UNITS})\b")
CLOCK = re.compile(r"\b(?:at|for)\s+([0-9]{1,2})(?::([0-9]{2}))?(?![0-9:.])\b")
SPOKEN_CLOCK = re.compile(rf"\bat (half past|quarter past|quarter to) ({NUMBER})\b")
LABELLED_TIMER = re.compile(r"^(?:set|start|put|make) (?:a|an|the) (.+?) (?:timer|alarm)\b")
LABELS = (
    re.compile(r"\b(?:called|named|labeled|labelled) (.+?)(?: (?:for|in|at) |$)"),
    re.compile(r"^remind (?:me|us) (?:in|at) .+? to (.+)$"),
    re.compile(r"^remind (?:me|us) to (.+?)(?: (?:in|at) |$)"),
    LABELLED_TIMER,
)


def number(text: str) -> Decimal:
    if text[0].isdigit():
        return Decimal(text)
    if text in {"a", "an"}:
        return Decimal(1)
    parts = text.replace("-", " ").split()
    return sum((Decimal(TENS.get(part, NUMBERS.get(part, 0))) for part in parts), Decimal(0))


def clock_time(text: str) -> str | None:
    if match := SPOKEN_CLOCK.search(text):
        phrase, spoken_hour = match.groups()
        hour = number(spoken_hour)
        if hour == int(hour) and 0 <= hour < 24:
            if phrase == "quarter to":
                return f"{(int(hour) - 1) % 24:02d}:45"
            return f"{int(hour):02d}:{30 if phrase == 'half past' else 15:02d}"
    for match in CLOCK.finditer(text):
        # "For 15 minutes" is relative. A plain number after "for" is ambiguous.
        following = text[match.end():]
        if re.match(rf"\s*(?:{UNITS})\b", following):
            continue
        meridiem = re.match(r"\s*(a\.?m\.?|p\.?m\.?)\b", following)
        if (match[2] is None and match[0].startswith("for ") and not meridiem
                and not re.match(r"\s*(?:o'?clock|h)\b", following)):
            continue
        if meridiem:
            clock_hour = int(match[1])
            if not 1 <= clock_hour <= 12:
                continue
            clock_hour = clock_hour % 12 + (12 if meridiem[1].startswith("p") else 0)
        else:
            clock_hour = int(match[1])
        minute = int(match[2] or 0)
        if clock_hour < 24 and minute < 60:
            return f"{clock_hour:02d}:{minute:02d}"
    return None


def timer_parameters(text: str) -> dict:
    parameters: dict[str, str | int | float] = {}
    for pattern in LABELS:
        if match := pattern.search(text):
            # "the 10-minute meatball timer" is labelled meatball, not "10-minute meatball".
            label = DURATION.sub("", match[1]).strip(" -")
            if label and not DURATION.fullmatch(label):
                parameters["label"] = label
                break

    if target := clock_time(text):
        parameters["local_time"] = target
        return parameters
    amounts: dict[str, Decimal] = {}
    for match in DURATION.finditer(text):
        amount, unit = match.groups()
        amounts[unit[0]] = number(amount)
    if re.search(r"\bhalf an? hour\b", text):
        amounts["h"], amounts["m"] = Decimal(0), Decimal(30)
    if re.search(r"\ban? hour and a?\s*half\b", text):
        amounts["m"] = Decimal(30)
    seconds = amounts.get("h", 0) * 3600 + amounts.get("m", 0) * 60 + amounts.get("s", 0)
    if seconds > 0:
        parameters["duration_seconds"] = int(seconds) if seconds == int(seconds) else float(seconds)
    return parameters
