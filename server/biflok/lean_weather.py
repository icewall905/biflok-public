"""A weather question the prompt already answers, put into words in one small round.

The household's forecast (now and tomorrow) is read into the turn before the model sees it
(see :mod:`biflok.weather_brief`). A request the router read as weather and nothing else,
by keyword and with a clear margin, that asks only about here and now or tomorrow, needs no
tools at all: offering ~170 of them made the model spend 10-13 seconds on one round that
called none (turns 1591, 1974). Such a turn gets no tools, no thinking and a short cap.
Anything else, a mixed request, another city or another day, takes the normal tool path,
where the weather tool can answer what the brief does not cover.
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from contextlib import aclosing, suppress

from . import llm

MIN_MARGIN = 0.8
MAX_TOKENS = 150
# Words a question about the brief's own weather (here, now, today or tomorrow) is made
# of. A word outside this set may name another place or day, which only the tool knows.
WORDS = frozenset("""
    a an any and are be bit chance cloudy cold coming currently current day degrees do does
    doing for forecast going gonna has have hey hot how i i'm is it it's its jacket coat
    know like look looking looks me mycroft need now ok okay out outside please quick rain
    raining rainy right should snow snowing so sun sunny still tell temperature the there
    this to today today's tomorrow tomorrow's tonight umbrella us warm we weather weather's
    wet what what's whats will wind windy with going morning afternoon evening later
    get give update again how's it'll what'll
""".split())
WORD = re.compile(r"[a-z']+")
PROMPT = ("\n\nAnswer this weather question from the <weather> block given with the request, in one or "
          "two short sentences. Name only what the block says.")


def covered(text: str) -> bool:
    """Whether every word of the request fits a question about the brief's own weather."""
    said = str(text or "").casefold().replace("’", "'")
    if re.search(r"\d", said):
        return False
    words = WORD.findall(said)
    return bool(words) and all(word.strip("'") in WORDS or word in WORDS for word in words)


def chosen(trace, text: str) -> bool:
    """Whether this turn is weather only, routed with confidence, and answered by the brief."""
    route = getattr(trace, "route", None)
    if route is None or not getattr(trace, "weather_briefed", False):
        return False
    return (route.reason == "keyword" and list(route.capabilities or ()) == ["weather"]
            and (route.margin or 0) >= MIN_MARGIN and covered(text))


async def stream(parts: AsyncGenerator[str, None]) -> AsyncGenerator[str, None]:
    """Stream an answer with thinking off and a short cap, leaving other calls untouched."""
    token = llm.stream_options.set({"thinking": False, "max_tokens": MAX_TOKENS})
    try:
        async with aclosing(parts) as source:
            async for part in source:
                yield part
    finally:
        # Closed from another context (a cancelled turn) the token no longer applies there.
        with suppress(ValueError, RuntimeError):
            llm.stream_options.reset(token)
