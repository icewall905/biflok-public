"""Preference keys are validated by the API and by the assistant's own tool."""

import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth
from biflok.api import create_app
from biflok.db import database_url
from biflok.identity import Principal
from biflok.people_api import PreferenceValues
from biflok.tools.personal import Preference, save_preference

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
VALUES = {
    "morning_time": "06:30",
    "evening_time": "20:00",
    "night_time": "22:15",
    "assistant_name": "Alfred",
    "formality": "casual",
    "emoji": False,
    "default_channel": "speaker",
    "brief_sections": ["weather", "reminders"],
    "default_list": "shopping",
}


@pytest.mark.parametrize(("field", "value"), [
    ("morning_time", "8:00"),
    ("evening_time", "24:00"),
    ("night_time", "19:60"),
    ("assistant_name", ""),
    ("formality", "shouty"),
    ("default_channel", "email"),
    ("emoji", "maybe"),
    ("brief_sections", "weather"),
    ("default_list", "the list"),
    ("default_list", "hardware"),
    ("default_list", "x" * 121),
])
def test_api_rejects_values_it_cannot_use(field, value):
    with pytest.raises(ValidationError):
        PreferenceValues(**{field: value})


@pytest.mark.parametrize(("key", "value"), [
    ("morning_time", "25:00"),
    ("assistant_name", "x" * 129),
    ("formality", "shouty"),
    ("emoji", "maybe"),
    ("default_channel", "email"),
    ("brief_sections", " , "),
    ("default_list", "todo.Shopping List"),
    ("default_list", "hardware"),
])
def test_tool_rejects_values_it_cannot_use(key, value):
    with pytest.raises(ValidationError):
        Preference(key=key, value=value)


@pytest.mark.skipif(not DATABASE, reason="requires disposable PostgreSQL")
def test_api_stores_every_validated_key():
    async def exercise():
        engine = create_async_engine(database_url())
        person = f"alex-{uuid4().hex[:12]}"
        app = create_app()
        app.state.db = engine
        app.dependency_overrides[auth.session_user] = lambda: {"username": "test-admin", "role": "admin"}
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                created = await client.post("/admin/api/people", json={"key": person, "display_name": "Alex"})
                assert created.status_code == 201
                path = f"/admin/api/people/{person}/preferences"
                saved = await client.put(path, json={"updated_at": created.json()["updated_at"], "values": VALUES})
                assert saved.status_code == 200, saved.text
                listed = {row["key"]: row["value"] for row in (await client.get(path)).json()["preferences"]}
                assert {key: listed[key] for key in VALUES} == VALUES
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": person})
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.skipif(not DATABASE, reason="requires disposable PostgreSQL")
def test_tool_stores_the_typed_value():
    async def exercise():
        engine = create_async_engine(database_url())
        person = f"alex-{uuid4().hex[:12]}"
        state = SimpleNamespace(db=engine)
        turn = SimpleNamespace(turn_id=uuid4(), _principal=Principal(person, "verified", "console_lab"))
        try:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind) VALUES (:key, 'Alex', 'adult')
                """), {"key": person})
            for key, value in (("morning_time", "7:30"), ("emoji", "no"),
                               ("default_channel", "Speaker"), ("brief_sections", "weather, reminders"),
                               ("default_list", "todo.tasks")):
                result = await save_preference(state, turn, Preference(key=key, value=value))
                assert (result.data, result.verified) == ({"saved": True, "key": key}, True)
            async with engine.connect() as connection:
                rows = (await connection.execute(text("""
                    SELECT key, value FROM person_preferences WHERE person_key = :key
                """), {"key": person})).mappings()
                assert {row["key"]: row["value"] for row in rows} == {
                    "morning_time": "07:30", "emoji": False, "default_channel": "speaker",
                    "brief_sections": ["weather", "reminders"], "default_list": "todo.tasks",
                }
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": person})
            await engine.dispose()

    asyncio.run(exercise())
