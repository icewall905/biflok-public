"""Read current conditions and five-day forecasts from OpenWeatherMap."""

from datetime import datetime, timedelta, timezone
from typing import Literal

import httpx
from pydantic import Field

from .registry import Tool, ToolArguments, ToolOutput

BASE = "https://api.openweathermap.org"


class WeatherArguments(ToolArguments):
    period: Literal["current", "forecast"]
    city: str | None = Field(default=None, min_length=2, max_length=100)


def conditions(row: dict, offset: int) -> list:
    measured = row["main"]
    details = row["weather"][0]
    return [datetime.fromtimestamp(row["dt"], timezone(timedelta(seconds=offset))).isoformat(timespec="minutes"),
            measured["temp"], details["description"], row.get("pop")]


def weather_tool(client: httpx.AsyncClient, city: str, language: str, units: str, key: str) -> Tool:
    async def lookup(arguments: WeatherArguments) -> ToolOutput:
        async def fetch(path: str, **params):
            response = await client.get(f"{BASE}/{path}", params={**params, "appid": key},
                                        follow_redirects=False)
            if not response.is_success:
                # The provider URL carries the credential. Do not retain it in an exception.
                raise LookupError("OpenWeatherMap request failed")
            return response.json()

        locations = await fetch("geo/1.0/direct", q=arguments.city or city, limit=1)
        if not locations:
            raise LookupError("OpenWeatherMap did not recognize that city")
        place = locations[0]
        current = arguments.period == "current"
        route = "weather" if current else "forecast"
        result = await fetch(f"data/2.5/{route}", lat=place["lat"], lon=place["lon"], lang=language, units=units)
        offset = result.get("timezone", 0) if current else result["city"].get("timezone", 0)
        rows = [result] if current else result["list"]
        return ToolOutput({
            "city": place["name"], "country": place["country"], "source": "OpenWeatherMap",
            "units": units,
            "columns": ["local_time", "temperature", "conditions", "precipitation_probability"],
            "conditions": [conditions(row, offset) for row in rows[:40]],
        })

    return Tool(
        "weather", f"Get live weather for the configured city ({city}) unless the user names another city. "
        "Use current for present conditions and forecast for later times or dates within five days. "
        "Only pass a city the user explicitly names.",
        WeatherArguments, lookup, "read",
    )
