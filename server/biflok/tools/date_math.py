"""Calendar arithmetic and local time through the caller's timezone."""

from datetime import date, datetime, timedelta, timezone
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field

from .registry import Tool, ToolArguments, ToolOutput
from .scheduling import LoadProfile


class DateArguments(ToolArguments):
    day: Annotated[date, Field(strict=False)] | None = None
    add_days: Annotated[int, Field(ge=-36500, le=36500)] = 0
    until: Annotated[date, Field(strict=False)] | None = None
    timezone: Annotated[str, Field(min_length=1, max_length=80)] | None = None


def date_math(settings: LoadProfile | None = None) -> Tool:
    async def evaluate(arguments: DateArguments) -> ToolOutput:
        person = await settings() if arguments.timezone is None and settings is not None else None
        try:
            zone = ZoneInfo(arguments.timezone or (person.timezone if person else "UTC"))
        except (ValueError, ZoneInfoNotFoundError):
            return ToolOutput({"error": "Use a timezone such as Europe/Copenhagen."}, verified=False)
        now = datetime.now(timezone.utc).astimezone(zone)
        start = arguments.day or now.date()
        try:
            result = start + timedelta(days=arguments.add_days)
        except OverflowError:
            return ToolOutput({"error": "The resulting date is outside the supported calendar."}, verified=False)
        return ToolOutput({
            "date": result.isoformat(),
            "weekday": result.strftime("%A"),
            "timezone": zone.key,
            "local_time": now.isoformat(),
            "days_until": (arguments.until - start).days if arguments.until is not None else None,
        })

    return Tool(
        "date.calculate",
        "Find the weekday of a date, add days to a date, count days between dates or find current "
        "local time in an IANA timezone. Dates are YYYY-MM-DD. Omit day to start from today.",
        DateArguments, evaluate, "read",
        keywords=("what day", "what weekday", "which day", "day of the week", "how many days",
                  "days from", "date", "today's date", "timezone", "time zone", "time in",
                  "local time", "what time is it", "what's the time", "what's the date", "days until",
                  "weeks until", "how long until", "how long ago", "week number", "day after",
                  "days between"),
    )
