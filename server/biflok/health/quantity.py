"""Quantity-ambiguity precheck for the food-logging writes (HG-14 gap B).

n8n ``mycroft-v2-nutrition`` (``E8JAfPnXE4IphYwf``) ran a "Detect Quantity Ambiguity" code
node before anything was logged and asked "which one?" when the utterance named two amounts
of one unit. Hale relied on the model for this; :func:`ambiguous_quantity` puts the check
back in code. The n8n node, verbatim::

    const simple = '(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|'
      + 'thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|'
      + 'forty|fifty|sixty|seventy|eighty|ninety)';
    const number = '(?:\\\\d+(?:[.,]\\\\d+)?|' + simple + '(?:[- ]' + simple + ')?|'
      + simple + ' hundred(?: and ' + simple + '(?:[- ]' + simple + ')?)?)';
    const separator = '(?:\\\\s*,\\\\s*|\\\\s+(?:or|no|sorry|rather|instead|i mean)\\\\s+)';
    const unit = '(grams?|grammes?|g|kilograms?|kilos?|kg|millilit(?:er|re)s?|ml)';
    const conflict = new RegExp('\\\\b(' + number + ')' + separator + '(' + number + ')\\\\s*'
      + unit + '\\\\b', 'i');

What is kept from n8n (n8n behaviour wins): a unit of mass or volume must follow the second
amount, so "2 or 3 apples", "1-2 slices", dates ("2026-12-22", "10/12") and times
("10-11") never trigger; the text is lowercased and its whitespace collapsed first.

What is extended:

* Danish separators ``eller``, ``nej``, ``undskyld``, ``rettere``, ``i stedet``,
  ``jeg mener`` next to n8n's English ones;
* digit ranges and alternatives ``200-300g``, ``200–300 g``, ``200/300 g`` (digits only, so
  the spoken "twenty-five g" stays one amount);
* the units ``l``, ``liter(s)``/``litre(s)``, ``dl`` and ``cl`` (Danish recipes use dl);
* the comma separator needs a space after it ("200, 300 g"), so a Danish decimal comma
  ("1,5 kg") is one amount, not "1 or 5 kg" as the n8n regex read it.

Danish number words ("to eller tre kg") are not matched: "to" is also the English word.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

__all__ = ["Ambiguity", "ambiguous_quantity", "ambiguity_in"]

_SIMPLE = (r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
           r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|"
           r"forty|fifty|sixty|seventy|eighty|ninety)")
_NUMBER = (rf"(?:\d+(?:[.,]\d+)?|{_SIMPLE}(?:[- ]{_SIMPLE})?|"
           rf"{_SIMPLE} hundred(?: and {_SIMPLE}(?:[- ]{_SIMPLE})?)?)")
_DIGITS = r"\d+(?:[.,]\d+)?"
# n8n's separator, with the comma needing a following space (Danish decimals) and the
# Danish words added.
_SEPARATOR = (r"(?:\s*,\s+|\s+(?:or|no|sorry|rather|instead|i mean"
              r"|eller|nej|undskyld|rettere|i stedet|jeg mener)\s+)")
_UNIT = (r"(grams?|grammes?|g|kilograms?|kilos?|kg|millilit(?:er|re)s?|ml"
         r"|lit(?:er|re)s?|l|dl|cl)")
_CONFLICT = re.compile(
    rf"\b({_NUMBER}){_SEPARATOR}({_NUMBER})\s*{_UNIT}\b"
    rf"|\b({_DIGITS})\s*[-–—/]\s*({_DIGITS})\s*{_UNIT}\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Ambiguity:
    first: str
    second: str
    unit: str
    phrase: str


def ambiguous_quantity(text: str) -> Ambiguity | None:
    """The first "200 or 300 g"-style pair of amounts in ``text``, or None."""
    folded = " ".join(str(text or "").lower().split())
    match = _CONFLICT.search(folded)
    if match is None:
        return None
    if match.group(1) is not None:
        first, second, unit = match.group(1), match.group(2), match.group(3)
    else:
        first, second, unit = match.group(4), match.group(5), match.group(6)
    return Ambiguity(first, second, unit, match.group(0))


def _strings(value: Any, depth: int = 0) -> list[str]:
    if isinstance(value, str):
        return [value]
    if depth > 3:
        return []
    if isinstance(value, dict):
        return [s for item in value.values() for s in _strings(item, depth + 1)]
    if isinstance(value, (list, tuple)):
        return [s for item in value for s in _strings(item, depth + 1)]
    return []


def ambiguity_in(*values: Any) -> Ambiguity | None:
    """The first ambiguous amount in any string of ``values`` (nested lists/dicts too)."""
    for value in values:
        for text in _strings(value):
            if found := ambiguous_quantity(text):
                return found
    return None
