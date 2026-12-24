"""Regression checks for the legacy weather and memory defaults."""

from datetime import datetime, timezone
import json
import os
import unittest
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import db
from biflok import conversation_settings
from biflok.conversation_settings import ConversationUpdate, get, save
from biflok.memory import MemoryStore
from biflok.mycroft_memory_import import import_memories
from biflok.settings_store import SecretBox
from biflok.tools.weather import WeatherArguments, weather_tool
from cryptography.fernet import Fernet


class WeatherTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_city_and_explicit_forecast_fit_tool_result(self):
        requests = []
        observation = {"dt": 1796724000, "main": {"temp": 7}, "weather": [{"description": "scattered clouds"}]}

        def reply(request):
            requests.append(request)
            if request.url.path == "/geo/1.0/direct":
                return httpx.Response(200, json=[{"name": "Fixture", "country": "DK", "lat": 48.18, "lon": 1.78}])
            if request.url.path.endswith("/weather"):
                return httpx.Response(200, json={**observation, "timezone": 3600})
            return httpx.Response(200, json={"city": {"timezone": 3600}, "list": [observation] * 40})

        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            tool = weather_tool(client, "copenhagen,dk", "en", "metric", "fixture")
            current = await tool.handler(WeatherArguments(period="current"))
            forecast = await tool.handler(WeatherArguments(period="forecast", city="Aarhus,DK"))
        self.assertEqual(current.data["conditions"][0][1], 7)
        self.assertEqual(len(forecast.data["conditions"]), 40)
        self.assertLess(len(json.dumps(forecast.data)), 3600)
        self.assertEqual([request.url.params.get("q") for request in requests], ["copenhagen,dk", None, "Aarhus,DK", None])
        self.assertEqual(requests[1].url.params["units"], "metric")
        self.assertEqual(requests[3].url.path, "/data/2.5/forecast")


class ConversationPublicValueTests(unittest.TestCase):
    def test_the_console_view_says_who_saved_the_defaults_and_hides_the_weather_key(self):
        saved_at = datetime(2026, 12, 10, 9, 30, tzinfo=timezone.utc)
        view = conversation_settings.public_value(
            {"history_turns": 8, "weather_key": "ciphertext"}, saved_at, "hugo",
        )
        self.assertEqual((view["updated_at"], view["updated_by"]), (saved_at.isoformat(), "hugo"))
        self.assertEqual(view["history_turns"], 8)
        self.assertTrue(view["has_weather_key"])
        self.assertNotIn("weather_key", view)
        self.assertNotIn("ciphertext", json.dumps(view))

    def test_an_unsaved_section_stamps_nothing(self):
        view = conversation_settings.public_value(None)
        self.assertEqual((view["updated_at"], view["updated_by"], view["has_weather_key"]),
                         (None, None, False))
        self.assertEqual(view["history_turns"], conversation_settings.ConversationSettings().history_turns)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class ConversationDefaultsTests(unittest.IsolatedAsyncioTestCase):
    async def test_settings_encrypt_provider_key_and_keep_it_on_edit(self):
        engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(engine.dispose)
        box = SecretBox(Fernet.generate_key().decode())
        try:
            original = ConversationUpdate(weather_city="copenhagen,dk", weather_key="fixture-weather", history_turns=20)
            public = await save(engine, "defaults-test", original, box)
            updated = ConversationUpdate(weather_city="Aarhus,DK", history_turns=18)
            await save(engine, "defaults-test", updated, box)
            preferences, stored = await get(engine)
            self.assertNotIn("weather_key", public)
            self.assertNotEqual(stored, "fixture-weather")
            self.assertEqual(box.decrypt(stored), "fixture-weather")
            self.assertEqual((preferences.weather_city, preferences.history_turns), ("Aarhus,DK", 18))
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM settings WHERE key = 'conversation'"))
                await connection.execute(text("DELETE FROM settings_revisions WHERE author = 'defaults-test'"))

    async def test_memory_import_is_idempotent_and_recall_is_scoped(self):
        engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(engine.dispose)
        person = f"fixture-{uuid4()}"
        record = {"id": 2147483647, "session_id": person, "category": "preferences", "memory_type": "fact",
                  "memory_value": "Prefers rooftop gardening", "memory_key": "gardening", "importance_score": 8,
                  "updated_at": "2026-01-01T00:00:00+00:00"}
        try:
            async with engine.begin() as connection:
                self.assertEqual((await import_memories(connection, [record]))["imported"], 1)
                self.assertEqual((await import_memories(connection, [record]))["already_present"], 1)
            store = MemoryStore(engine)
            matches = await store.relevant(person, "What do I like about gardens?", 5)
            self.assertEqual([item.content for item in matches], [record["memory_value"]])
            self.assertEqual(await store.relevant(person, "unrelated trombone", 5), [])
            self.assertEqual(await store.relevant("other", "gardens", 5), [])
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM memory_events WHERE person = :person"), {"person": person})
                await connection.execute(text("DELETE FROM memories WHERE person = :person"), {"person": person})
