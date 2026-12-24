"""The forecast kept warm, so a weather turn is answered in one model round."""

from datetime import datetime, timedelta, timezone
import unittest
from types import SimpleNamespace

import httpx

from biflok import weather_brief

ZONE = timezone(timedelta(hours=1))


def moment(hours: int, days: int = 0) -> datetime:
    """A local moment in the household's own zone, as the provider reports it."""
    return datetime(2026, 12, 10, hours, tzinfo=ZONE) + timedelta(days=days)


def row(at: datetime, temperature: float, conditions: str, chance: float | None = None) -> dict:
    return {"dt": int(at.timestamp()), "main": {"temp": temperature}, "weather": [{"description": conditions}],
            **({"pop": chance} if chance is not None else {})}


class WeatherTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests: list[str] = []

    def transport(self, *, failing: bool = False) -> httpx.MockTransport:
        forecast = [
            row(moment(12), 4.2, "light rain", .7),          # today
            row(moment(15), 5.0, "light rain", .6),
            row(moment(9, days=1), 1.0, "overcast clouds", .2),   # tomorrow
            row(moment(12, days=1), 3.4, "overcast clouds", .3),
            row(moment(15, days=1), 5.6, "light rain", .5),
            row(moment(9, days=2), 7.0, "clear sky"),
        ]

        def respond(request: httpx.Request):
            self.requests.append(request.url.path)
            if failing:
                return httpx.Response(500, json={})
            if request.url.path == "/geo/1.0/direct":
                return httpx.Response(200, json=[{"name": "Copenhagen", "country": "DK",
                                                  "lat": 48.88, "lon": 2.38}])
            if request.url.path == "/data/2.5/weather":
                return httpx.Response(200, json={**row(moment(9), 3.6, "light rain", .7), "timezone": 3600})
            if request.url.path == "/data/2.5/forecast":
                return httpx.Response(200, json={"city": {"timezone": 3600}, "list": forecast})
            return httpx.Response(404, json={})

        return httpx.MockTransport(respond)

    def state(self, *, failing: bool = False) -> SimpleNamespace:
        client = httpx.AsyncClient(transport=self.transport(failing=failing))
        self.addAsyncCleanup(client.aclose)
        return SimpleNamespace(client=client)

    async def read(self, state, *, city="Copenhagen", wanted=True, at=0.0, units="metric"):
        return await weather_brief.block(state, city=city, language="en", units=units,
                                        key="fixture", wanted=wanted, at=at)

    async def test_a_weather_turn_reads_now_and_tomorrow_in_one_block(self):
        text = await self.read(self.state())
        self.assertTrue(text.startswith("<weather>"))
        self.assertIn("Now in Copenhagen: 4 °C, light rain, 70 % chance of precipitation.", text)
        # Tomorrow is the household's tomorrow, not the provider's third day.
        self.assertIn("Tomorrow in Copenhagen: high 6 °C, low 1 °C, around midday 3 °C, overcast clouds.", text)
        self.assertNotIn("clear sky", text)
        self.assertEqual(self.requests.count("/data/2.5/weather"), 1)

    async def test_the_forecast_is_kept_for_ten_minutes(self):
        state = self.state()
        first = await self.read(state, at=100.0)
        reads = len(self.requests)
        self.assertEqual(await self.read(state, at=100.0 + weather_brief.CACHE_SECONDS, wanted=False), first)
        self.assertEqual(len(self.requests), reads)
        # Past the ten minutes, a turn that asks again reads the provider once more.
        await self.read(state, at=101.0 + weather_brief.CACHE_SECONDS)
        self.assertEqual(len(self.requests), reads * 2)

    async def test_a_turn_about_something_else_never_waits_for_the_weather(self):
        state = self.state()
        self.assertEqual(await self.read(state, wanted=False), "")
        self.assertEqual(self.requests, [])

    async def test_a_forecast_read_failure_leaves_the_turn_to_the_tool(self):
        state = self.state(failing=True)
        self.assertEqual(await self.read(state), "")
        self.assertIsNone(getattr(state, "weather_brief", None))

    async def test_another_city_or_another_unit_is_read_again(self):
        state = self.state()
        await self.read(state)
        reads = len(self.requests)
        # Another city is a different forecast, so the cache says nothing about it.
        self.assertEqual(await self.read(state, city="Aarhus", wanted=False), "")
        self.assertEqual(len(self.requests), reads)
        await self.read(state, city="Aarhus", at=0.0)
        self.assertEqual(len(self.requests), reads * 2)
        await self.read(state, city="Aarhus", units="imperial", at=0.0)
        self.assertEqual(len(self.requests), reads * 3)

    def test_the_words_that_ask_for_the_weather(self):
        for text in ("what's the weather like", "do I need an umbrella today",
                     "is it going to rain tomorrow", "how cold is it outside"):
            self.assertTrue(weather_brief.asked(text), text)
        for text in ("make the office cosier", "what time is it", "set a timer for five minutes"):
            self.assertFalse(weather_brief.asked(text), text)

    def test_a_missing_forecast_still_says_what_it_is_doing_now(self):
        current = {"city": "Copenhagen", "conditions": [["2026-12-10T09:00:00+01:00", 3.6, "light rain", None]]}
        text = weather_brief.briefed(current, {}, "metric")
        self.assertIn("Now in Copenhagen: 4 °C, light rain.", text)
        self.assertNotIn("Tomorrow", text)
