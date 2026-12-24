"""Wording that asks for a durable research report and the depth it names."""

from __future__ import annotations

import re
from typing import Literal

Depth = Literal["quick", "normal", "deep"]

# A request routes to the Researcher when it uses report wording. Plain questions such as
# "what's the weather" or "search my mail" never match any of these.
REPORT_REQUEST = re.compile(r"""
    (?:
        \bresearch(?:es|ed|ing)?\b
      | \bdeep[-\s]+dive\b
      | \bdeep[-\s]+research\b
      | \bfind\s+out\s+properly\b
      | \bundersøg\s+grundigt\b
      | \blav(?:e)?\s+(?:en\s+|et\s+)?rapport\b
      | \bskriv(?:e)?\s+(?:en\s+|et\s+)?rapport\b
      | (?:\bwrite|\bmake|\bdo|\bcreate|\bproduce)\s+(?:me\s+)?(?:a\s+|an\s+)?report\b
      | \bresearch\s+report\b
    )
""", re.IGNORECASE | re.VERBOSE)

# Matrix research workers only start a report for wording that clearly asks for one.
# Bare "research" stays on the existing collect-and-reply path, notably the existing
# "Research the model card and report back." request.
ASK_REPORT = re.compile(r"""
    (?:
        \bdeep[-\s]+dive\b
      | \bdeep[-\s]+research\b
      | \bresearch\s+report\b
      | (?:\bwrite|\bmake|\bdo|\bcreate|\bproduce)\s+(?:me\s+)?(?:a\s+|an\s+)?report\b
      | \blav(?:e)?\s+(?:en\s+|et\s+)?rapport\b
      | \bskriv(?:e)?\s+(?:en\s+|et\s+)?rapport\b
      | \bundersøg\s+grundigt\b
      | \bfind\s+out\s+properly\b
      | \bdybdegående\b
    )
""", re.IGNORECASE | re.VERBOSE)

QUICK = re.compile(r"\b(?:quick|quickly|hurtigt?)\b", re.IGNORECASE)
DEEP = re.compile(
    r"\b(?:deep(?:er|est)?|deeply|grundig(?:t|e)?|dybdegående|"
    r"rapport(?:er|en)?|reports?)\b",
    re.IGNORECASE,
)


def is_report_request(text: str | None) -> bool:
    """Whether the words ask the Researcher for a durable report."""
    return bool(REPORT_REQUEST.search(str(text or "")))


def asks_for_report(text: str | None) -> bool:
    """Whether the words clearly ask for a report (narrower, for Matrix research jobs)."""
    return bool(ASK_REPORT.search(str(text or "")))


def report_depth(text: str | None) -> Depth:
    """The depth the wording names: quick first, then deep, otherwise normal."""
    value = str(text or "")
    if QUICK.search(value):
        return "quick"
    if DEEP.search(value):
        return "deep"
    return "normal"
