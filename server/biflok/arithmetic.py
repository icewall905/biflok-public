"""Answer plain spoken sums without a model.

A model that is offered a calculator still answers "six plus four" from memory, and a
small one gets it wrong ("Fourteen."). A sum of two or three spoken numbers has exactly one
answer, so it is worked out here and never reaches the model.
"""

from collections import OrderedDict
from decimal import Decimal, DivisionByZero, InvalidOperation
from time import monotonic
import re

from .routing.timers import NUMBER, NUMBERS, TENS, UNITS, number

OPERATORS = {
    "plus": "+", "+": "+", "and": "+", "add": "+",
    "minus": "-", "-": "-", "less": "-", "take away": "-",
    "times": "*", "x": "*", "*": "*", "multiplied by": "*",
    "divided by": "/", "/": "/", "over": "/",
}
OPERATOR = "|".join(re.escape(word) for word in sorted(OPERATORS, key=len, reverse=True))
# A spoken number that uses a scale: "two hundred and eighty-eight", "one thousand and
# forty-three". ``routing.timers`` reads one or two words; a person saying a big number
# puts "hundred" and "thousand" in the middle of it.
# The tens go first: "eighty-eight" must not be read as "eight", the rest of it as a sum.
UNIT = (rf"(?:(?:{'|'.join(TENS)})(?:[ -](?:one|two|three|four|five|six|seven|eight|nine))?"
        rf"|an|a|{'|'.join(NUMBERS)})")
HUNDREDS = rf"{UNIT}[ -]+hundred(?:[ -]+and)?(?:[ -]+{UNIT})?"
THOUSANDS = rf"{UNIT}[ -]+thousand(?:[ -]+and)?(?:[ -]+{UNIT})?(?:[ -]+hundred(?:[ -]+and)?(?:[ -]+{UNIT})?)?"
PHRASE = rf"(?:{THOUSANDS}|{HUNDREDS}|{UNIT})"
SCALE = re.compile(r"\b(?:hundred|thousand)\b")
SCALES = {"hundred": 100, "thousand": 1000}
VALUE = rf"(?:minus |negative )?(?:{PHRASE}|{NUMBER})"
SUM = re.compile(
    rf"^(?:(?:hey |ok |okay )?(?:mycroft|biflok)[, ]+)?"
    rf"(?:what(?: is|'s)|whats|how much is|calculate|compute)\s+"
    rf"(?P<expression>{VALUE}(?:\s*(?:{OPERATOR})\s*{VALUE}){{1,2}})"
)
# What may follow the sum: a request for the number itself, and nothing else.
INSTRUCTION = re.compile(
    r"(?:[\s,.?!]*(?:(?:just|only|please)\s+)*(?:(?:give|tell)\s+(?:me\s+)?)?"
    r"(?:(?:just|only)\s+)?(?:the\s+)?(?:number|answer|total)(?:\s+only)?)?[\s,.?!]*",
    re.IGNORECASE,
)
# "Add one to that number" is about the answer just given, in the room it was given in.
FOLLOW_UP = re.compile(
    rf"^(?:(?:hey |ok |okay )?(?:mycroft|biflok)[, ]+)?"
    rf"add (?P<amount>{VALUE}) to (?:that|it)(?: (?:number|answer|total))?[.,]?$"
)
TOKEN = re.compile(rf"(?P<operator>{OPERATOR})|(?P<value>{VALUE})")
# A spoken answer is only useful for the next sentence or two: after two minutes the
# person has moved on, and "add one to that" means something else.
ANSWER_MEMORY_SECONDS = 120.0
ANSWER_MEMORY_LIMIT = 512
_answers: OrderedDict[str, tuple[float, Decimal]] = OrderedDict()


def phrase(text: str) -> Decimal:
    """A number built with scale words: "two hundred and eighty-eight" is 288."""
    total = 0
    current = 0
    for word in text.replace("-", " ").split():
        if word == "and":
            continue
        if word in SCALES:
            current = (current or 1) * SCALES[word]
            if SCALES[word] == 1000:
                total += current
                current = 0
        else:
            current += int(number(word))
    return Decimal(total + current)


def value(text: str) -> Decimal:
    negative = text.startswith(("minus ", "negative "))
    text = text.removeprefix("minus ").removeprefix("negative ").strip()
    amount = phrase(text) if SCALE.search(text) else number(text)
    return -amount if negative else amount


def evaluate(expression: str) -> Decimal | None:
    tokens = [(match.lastgroup, match.group(0).strip()) for match in TOKEN.finditer(expression)]
    if not tokens or tokens[0][0] != "value":
        return None
    values = [value(tokens[0][1])]
    operators = []
    for kind, text in tokens[1:]:
        if kind == "operator":
            operators.append(OPERATORS[text])
        else:
            values.append(value(text))
    if len(values) != len(operators) + 1:
        return None
    # Multiplication and division bind tighter, as anyone saying it would mean.
    try:
        index = 0
        while index < len(operators):
            if operators[index] in "*/":
                left, right = values[index], values[index + 1]
                values[index:index + 2] = [left * right if operators[index] == "*" else left / right]
                operators.pop(index)
            else:
                index += 1
        result = values[0]
        for operator, right in zip(operators, values[1:]):
            result = result + right if operator == "+" else result - right
    except (DivisionByZero, InvalidOperation, ZeroDivisionError):
        return None
    return result


def spoken(result: Decimal) -> str:
    rounded = round(result, 4)
    text = f"{rounded.normalize():f}" if rounded != rounded.to_integral() else f"{int(rounded)}"
    return text


def remember(source: str | None, result: Decimal, *, at: float | None = None) -> None:
    """Keep the answer this satellite was given, for "add one to that number"."""
    if not source:
        return
    _answers.pop(source, None)
    _answers[source] = (monotonic() if at is None else at, result)
    while len(_answers) > ANSWER_MEMORY_LIMIT:
        _answers.popitem(last=False)


def recalled(source: str | None, *, at: float | None = None) -> Decimal | None:
    """The answer this satellite was given in the last two minutes, if any."""
    if not source or source not in _answers:
        return None
    given, result = _answers[source]
    return result if (monotonic() if at is None else at) - given <= ANSWER_MEMORY_SECONDS else None


def reply(text: str, *, previous: Decimal | None = None, source: str | None = None) -> str | None:
    """The answer to a plain sum, or None when the request is anything more.

    ``previous`` is the answer the same room was given last, which "add one to that
    number" builds on; ``source`` names the satellite, so the answer it hears is the one
    remembered for the next turn there.
    """
    cleaned = " ".join(text.casefold().replace("×", " x ").replace("÷", " / ").split())
    if (follow := FOLLOW_UP.fullmatch(cleaned)) is not None:
        if previous is None:
            return None
        result = previous + value(follow["amount"])
    else:
        if (match := SUM.match(cleaned)) is None or not INSTRUCTION.fullmatch(cleaned[match.end():]):
            return None
        result = evaluate(match["expression"])
        if result is None:
            return None
    remember(source, result)
    return f"{spoken(result)}."


# "If it's four twenty now in three hours, will it be eighteen twenty?" (turn 2432). Both the
# time and the wait are in the words, so nothing here reads the real clock.
def _time(name: str) -> str:
    return (rf"(?P<{name}_hour>{NUMBER})(?:[: ](?P<{name}_minute>[0-9]{{2}}|(?:oh|o) (?:{'|'.join(NUMBERS)})|{NUMBER}))?"
            rf"(?: ?o'?clock)?(?: ?(?P<{name}_half>[ap])\.?m\b\.?)?")


CLOCK_SUM = re.compile(
    rf"(?:(?:hey |ok |okay )?(?:mycroft|biflok)[, ]+)?(?:so[, ]+)?if (?:it's|it is|its|the time is) {_time('start')}"
    rf"(?: (?:right )?now)?,? (?:then )?in (?P<amount>half an|{NUMBER}) (?P<unit>{UNITS})(?: time)?,? "
    rf"(?:then )?(?:will it be {_time('claim')}|(?:what time (?:will it be|is it)|what will the time be))(?: then)?[?.! ]*"
)


def _clock(match: re.Match, name: str) -> tuple[int, bool] | None:
    """Minutes past midnight, and whether the words said which half of the day it is."""
    said = match[f"{name}_minute"]
    hour, minute = number(match[f"{name}_hour"]), number(re.sub(r"^(?:oh|o) ", "", said)) if said else Decimal(0)
    half = match[f"{name}_half"]
    if hour != int(hour) or minute != int(minute) or minute > 59 or hour > (12 if half else 23) or (half and not hour):
        return None
    if half:
        hour = hour % 12 + (12 if half == "p" else 0)
    return int(hour) * 60 + int(minute), bool(half) or not 1 <= hour <= 12


def clock_sum(text: str) -> str | None:
    """What a clock shows some time after a time that was said, or None for anything else."""
    match = CLOCK_SUM.fullmatch(" ".join(text.casefold().replace("\u2019", "'").split()))
    if match is None or (start := _clock(match, "start")) is None:
        return None
    amount = Decimal("0.5") if match["amount"] == "half an" else number(match["amount"])
    wait = amount * {"h": 60, "m": 1}.get(match["unit"][0], 0)
    if not wait or wait != int(wait):
        return None
    end, known = (start[0] + int(wait)) % 1440, start[1]
    claim = _clock(match, "claim") if match["claim_hour"] else None
    if match["claim_hour"] and claim is None:
        return None
    # "Four twenty" is either half of the day, and so is what follows it. It is said the way
    # the person says their times: "nineteen twenty" to somebody who asked about eighteen.
    whole_day = claim[0] >= 780 if claim else start[0] >= 780 and not match["start_half"]
    if not known and whole_day:
        end = end % 720 + 720
    hour = end // 60 if whole_day else end // 60 % 12 or 12
    then = f"{hour}:{end % 60:02d}" + ((" PM" if end >= 720 else " AM") if match["start_half"] and not whole_day else "")
    if claim is None:
        return f"It'll be {then}."
    same = end == claim[0] if known and claim[1] else end % 720 == claim[0] % 720
    return f"Yes, it'll be {then}." if same else f"No, it'll be {then}."
