"""The current conditions and tomorrow's forecast, read before the turn that asks for them.

A weather turn is two model rounds today: one to choose the tool and one to put what it
says into words. The forecast itself changes slowly, so the household's own weather is
fetched once when a turn first asks about it and kept for ten minutes; every weather turn
inside that window is answered in one round, from the block this adds to the prompt, with
no tool call at all. A question about another city, or about a date beyond tomorrow, still
calls the weather tool, because only the tool knows what was asked.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import asyncio
import logging
from time import monotonic

import httpx

from . import pipeline
from .tools.weather import WeatherArguments, weather_tool

logger = logging.getLogger("uvicorn.error")

# How long a fetched forecast is trusted. The provider itself updates every ten minutes.
CACHE_SECONDS = 600.0
# The turn that asks is waiting for this read, so it may not outlast the tool call it saves.
FETCH_SECONDS = 4.0
UNITS = {"metric": "°C", "imperial": "°F", "standard": "K"}
# The hour tomorrow is described at, when the forecast covers the whole day.
MIDDAY = 12


@dataclass(frozen=True)
class Brief:
    """One fetched forecast, and what it was fetched for."""

    text: str
    expires: float
    city: str
    language: str
    units: str


def asked(text: str) -> bool:
    """Whether the turn asks about the weather at all.

    The words are the ones the weather tool is offered for, so the forecast is ready on
    exactly the turns that would otherwise spend a round choosing that tool.
    """
    words = pipeline.tokens(text)
    return any(pipeline.tokens(word) in words for word in pipeline.KEYWORDS["weather"])


def said(moment: str) -> datetime | None:
    """One forecast row's own local time, which the provider reports with its offset."""
    try:
        return datetime.fromisoformat(moment)
    except (TypeError, ValueError):
        return None


def temperature(value) -> str | None:
    """A degree count as a brief says it: whole numbers, because nobody asks for decimals."""
    return f"{round(value)}" if isinstance(value, (int, float)) else None


def line(rows: list, unit: str) -> str:
    """Tomorrow in one line: how high and low it goes, and what midday looks like."""
    known = [row for row in rows if temperature(row[1]) is not None]
    if not known:
        return ""
    midday = min(known, key=lambda row: abs((said(row[0]) or datetime.min).hour - MIDDAY))
    parts = [f"high {temperature(max(row[1] for row in known))} {unit}",
             f"low {temperature(min(row[1] for row in known))} {unit}",
             f"around midday {temperature(midday[1])} {unit}"]
    if isinstance(midday[2], str) and midday[2].strip():
        parts.append(midday[2].strip())
    return ", ".join(parts)


def briefed(current: dict, forecast: dict, units: str) -> str:
    """The block a weather turn is answered from: now, and tomorrow, in one place."""
    unit = UNITS.get(units, UNITS["metric"])
    rows = current.get("conditions") or []
    if not rows:
        return ""
    city = str(current.get("city") or "").strip()
    seen = said(rows[0][0])
    today: date | None = seen.date() if seen is not None else None
    details: list[str] = []
    if (degrees := temperature(rows[0][1])) is not None:
        details.append(f"{degrees} {unit}")
    if isinstance(rows[0][2], str) and rows[0][2].strip():
        details.append(rows[0][2].strip())
    chance = rows[0][3] if len(rows[0]) > 3 else None
    if isinstance(chance, (int, float)):
        details.append(f"{round(chance * 100)} % chance of precipitation")
    if not details:
        return ""
    lines = [f"Now in {city}: {', '.join(details)}." if city else f"Now: {', '.join(details)}."]
    tomorrow = [row for row in forecast.get("conditions") or []
                if today is not None and (moment := said(row[0])) is not None
                and moment.date() == today + timedelta(days=1)]
    if tomorrow and (described := line(tomorrow, unit)):
        lines.append(f"Tomorrow in {city}: {described}." if city else f"Tomorrow: {described}.")
    lines.append("Answer a question about the weather where the household lives from this, "
                 "without calling the weather tool. Call the tool only for another city, or "
                 "for a day beyond tomorrow.")
    return "<weather>\n" + "\n".join(lines).replace("<", "\\u003c") + "\n</weather>"


async def read(state, *, city: str, language: str, units: str, key, at: float | None = None) -> Brief | None:
    """Fetch the household's weather once, and keep it for the next ten minutes."""
    tool = weather_tool(state.client, city, language, units, key)
    try:
        async with asyncio.timeout(FETCH_SECONDS):
            current, forecast = await asyncio.gather(
                tool.handler(WeatherArguments(period="current")),
                tool.handler(WeatherArguments(period="forecast")),
            )
        text = briefed(current.data, forecast.data, units)
    except (TimeoutError, httpx.HTTPError, LookupError, ValueError, TypeError, KeyError, IndexError):
        # The turn goes on as it did before: the model is left to call the tool itself.
        logger.warning("The weather forecast could not be read")
        return None
    if not text:
        return None
    brief = Brief(text, (monotonic() if at is None else at) + CACHE_SECONDS, city, language, units)
    state.weather_brief = brief
    return brief


async def block(
    state, *, city: str, language: str, units: str, key, wanted: bool, at: float | None = None,
) -> str:
    """The cached forecast as prompt text, fetched now only when this turn asks for it.

    A turn that asks about something else is never held up for the weather: it is given
    what is already cached, and the fetch happens on the turn that needs it.
    """
    now = monotonic() if at is None else at
    cached = getattr(state, "weather_brief", None)
    if isinstance(cached, Brief) and cached.expires >= now \
            and (cached.city, cached.language, cached.units) == (city, language, units):
        return cached.text
    if not wanted:
        return ""
    fetched = await read(state, city=city, language=language, units=units, key=key, at=now)
    return fetched.text if fetched is not None else ""
