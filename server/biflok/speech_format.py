"""What a reply looks like once it is going to be spoken aloud.

A satellite hands the text to Home Assistant's speech layer, which reads what it is
given and nothing more: asterisks, hash marks and bullet characters are either spelled
out or swallowed. Nothing here changes what a chat client or the console is sent.
"""

import re

FENCE = re.compile(r"```[a-zA-Z0-9]*")
BOLD = re.compile(r"\*\*|__|`")
HEADER = re.compile(r"^[ \t]*#{1,6}[ \t]+", re.MULTILINE)
BULLET = re.compile(r"^[ \t]*(?:[-*+•]|\d{1,3}[.)])[ \t]+", re.MULTILINE)
SPACE = re.compile(r"[ \t]{2,}")
BLANK_LINES = re.compile(r"\n{3,}")
# A tail that may still grow into Markdown: the markers themselves, and a line that has
# begun with what could be a bullet or a header.
MARKER_TAIL = re.compile(r"[*_#`~]+$")
LINE_START_TAIL = re.compile(r"\n[ \t]*(?:[-+•]|\d{1,3}[.)])?[ \t]*$")


def split_markdown(text: str) -> tuple[str, str]:
    """The text that can be cleaned now, and a tail that may still become Markdown."""
    found = [match for pattern in (MARKER_TAIL, LINE_START_TAIL) if (match := pattern.search(text))]
    if not found:
        return text, ""
    at = min(match.start() for match in found)
    return text[:at], text[at:]


def plain(text: str) -> str:
    """The same reply without the Markdown that would be read out as punctuation.

    The whitespace at the edges is left alone: a reply is cleaned in the pieces it is
    streamed in, and the piece that follows a full stop starts with a space.
    """
    cleaned = BULLET.sub("", HEADER.sub("", FENCE.sub("", BOLD.sub("", text))))
    return BLANK_LINES.sub("\n\n", SPACE.sub(" ", cleaned))


# A percentage, a temperature and a clock time each reach the speech layer as digits
# from one reply and as words from the next (the fast path writes "40 percent", the
# profiles ask the model for "forty percent"). They are all said the same way here.
PERCENT = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d+)?)\s*(?:%|percent\b)")
DEGREES = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d+)?)\s*(?:°\s*(?:([CF])\b)?|degrees?\b)")
CLOCK = re.compile(r"(?<![\w.:])(\d{1,2}):([0-5]\d)(?![\d:])")
ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen").split()
TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
SCALES = ((1_000_000, "million"), (1000, "thousand"), (100, "hundred"))


def words(value: int) -> str:
    """An integer the way it is said aloud: 288 is "two hundred and eighty-eight"."""
    if value < 0:
        return "minus " + words(-value)
    if value < 20:
        return ONES[value]
    if value < 100:
        tens, ones = divmod(value, 10)
        return TENS[tens] + (f"-{ONES[ones]}" if ones else "")
    for scale, name in SCALES:
        if value >= scale:
            count, rest = divmod(value, scale)
            return f"{words(count)} {name}" + (f" and {words(rest)}" if rest else "")
    raise AssertionError("unreachable")


def spoken_number(text: str) -> str:
    """A written number said aloud, decimals included: 2.5 is "two point five"."""
    whole, _, fraction = text.partition(".")
    said = words(int(whole)) if whole else "zero"
    if fraction:
        said += " point " + " ".join(ONES[int(digit)] for digit in fraction)
    return said


def clock(hour: int, minute: int) -> str:
    """A clock time said aloud: 8:05 is "eight oh five", 9:00 is "nine o'clock"."""
    if not minute:
        return f"{words(hour)} o'clock"
    if minute < 10:
        return f"{words(hour)} oh {words(minute)}"
    return f"{words(hour)} {words(minute)}"


def numbers(text: str) -> str:
    """The reply with the numbers a voice reads out said as words."""
    def percent(match: re.Match) -> str:
        return f"{spoken_number(match[1])} percent"

    def degrees(match: re.Match) -> str:
        scale = {"C": " Celsius", "F": " Fahrenheit"}.get(match[2] or "", "")
        return f"{spoken_number(match[1])} degrees{scale}"

    text = PERCENT.sub(percent, text)
    text = DEGREES.sub(degrees, text)
    return CLOCK.sub(lambda match: clock(int(match[1]), int(match[2])), text)
