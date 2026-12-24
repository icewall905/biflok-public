"""The memory v2 switches: their defaults, their clamping and the console round-trip."""

from dataclasses import FrozenInstanceError, asdict
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from biflok import auth, memory_v2_settings
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.memory_v2_settings import MemoryV2Settings, from_value
from biflok.settings_store import SecretBox, recent_settings_revisions

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
DEFAULTS = {
    "enabled": False,
    "session_gap_min": 30,
    "personal_history_turns": 12,
    "satellite_thread_turns": 6,
    "satellite_window_min": 10,
    "sticky_seconds": 180,
    "recall_budget_chars": 1_600,
    "recall_max_items": 6,
    "recall_min_score": 0.35,
    "episode_min_turns": 2,
}
STAMPED = set(DEFAULTS) | {"updated_at", "updated_by"}


def down(source) -> None:
    """A stored row that cannot be read, the way a database that went away looks."""
    raise OperationalError("SELECT value FROM settings", {"key": "memory_v2"}, RuntimeError("gone"))


class MemoryV2DefaultsTests(unittest.TestCase):
    def test_an_unsaved_section_is_off_with_small_numbers(self):
        self.assertEqual(asdict(MemoryV2Settings()), DEFAULTS)

    def test_nothing_stored_reads_as_the_defaults(self):
        for value in (None, {}, [], "nonsense", 7):
            self.assertEqual(from_value(value), MemoryV2Settings(), value)

    def test_unknown_keys_are_ignored(self):
        self.assertEqual(from_value({"person": "hugo", "sticky_seconds": 90}),
                         MemoryV2Settings(sticky_seconds=90))

    def test_a_saved_section_round_trips(self):
        stored = {**DEFAULTS, "enabled": True, "personal_history_turns": 8, "recall_min_score": 0.6}
        self.assertEqual(from_value(stored),
                         MemoryV2Settings(enabled=True, personal_history_turns=8, recall_min_score=0.6))

    def test_the_switches_a_turn_holds_cannot_be_changed_under_it(self):
        with self.assertRaises(FrozenInstanceError):
            MemoryV2Settings().enabled = True


class MemoryV2ClampingTests(unittest.TestCase):
    def test_personal_history_stops_at_thirty_exchanges(self):
        self.assertEqual(from_value({"personal_history_turns": 30}).personal_history_turns, 30)
        self.assertEqual(from_value({"personal_history_turns": 31}).personal_history_turns, 30)
        self.assertEqual(from_value({"personal_history_turns": 10_000}).personal_history_turns, 30)

    def test_a_stored_value_outside_its_range_is_pulled_back_in(self):
        clamped = {
            "session_gap_min": (0, 1),
            "personal_history_turns": (-4, 0),
            "satellite_thread_turns": (100, 30),
            "satellite_window_min": (-1, 0),
            "sticky_seconds": (-30, 0),
            "recall_budget_chars": (1_000_000, 8_000),
            "recall_max_items": (50, 20),
            "recall_min_score": (-1, 0.0),
            "episode_min_turns": (0, 1),
        }
        for name, (stored, expected) in clamped.items():
            self.assertEqual(getattr(from_value({name: stored}), name), expected, name)
        self.assertEqual(from_value({"sticky_seconds": 99_999}).sticky_seconds, 3_600)
        self.assertEqual(from_value({"recall_min_score": 2.5}).recall_min_score, 1.0)

    def test_a_value_that_is_not_a_number_reads_as_the_default(self):
        for name in DEFAULTS:
            if name == "enabled":
                continue
            for stored in ("many", None, True, [], {}):
                self.assertEqual(getattr(from_value({name: stored}), name), DEFAULTS[name], (name, stored))
        self.assertEqual(from_value({"recall_min_score": float("nan")}).recall_min_score, 0.35)
        self.assertEqual(from_value({"recall_min_score": float("inf")}).recall_min_score, 0.35)

    def test_only_a_real_switch_turns_the_section_on(self):
        self.assertFalse(from_value({"enabled": "true"}).enabled)
        self.assertFalse(from_value({"enabled": 1}).enabled)
        self.assertTrue(from_value({"enabled": True}).enabled)

    def test_a_whole_number_reads_a_stored_float_as_its_whole_part(self):
        self.assertEqual(from_value({"satellite_thread_turns": 4.9}).satellite_thread_turns, 4)

    def test_the_console_clamps_what_it_is_handed(self):
        self.assertEqual(MemoryV2Settings(recall_max_items=99).recall_max_items, 20)
        self.assertEqual(MemoryV2Settings(recall_min_score=-2).recall_min_score, 0.0)


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class MemoryV2SettingsDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.author = f"memory-v2-fixture-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.sessions = async_sessionmaker(self.engine)
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="memory-v2-fixture", secret_key=Fernet.generate_key().decode(),
            primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.app.state.secret_box = SecretBox(self.app.state.settings.secret_key.get_secret_value())
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": self.author, "role": "admin"}
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.clear)
        self.addAsyncCleanup(memory_v2_settings.invalidate)
        await self.clear()
        memory_v2_settings.invalidate()

    async def clear(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = 'memory_v2'"))
            await connection.execute(
                text("DELETE FROM settings_revisions WHERE author = :author"), {"author": self.author},
            )

    async def store(self, value: dict) -> None:
        """Write the row directly, so the cache under test is not invalidated."""
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO settings (key, value, updated_by)
                VALUES ('memory_v2', CAST(:value AS jsonb), :author)
                ON CONFLICT (key) DO UPDATE SET
                    value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by
            """), {"value": json.dumps(value), "author": self.author})

    async def stored(self) -> dict:
        async with self.engine.connect() as connection:
            return json.loads(await connection.scalar(
                text("SELECT value::text FROM settings WHERE key = 'memory_v2'"),
            ))

    async def client(self, role: str = "admin") -> httpx.AsyncClient:
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": self.author, "role": role}
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://console.test")

    async def test_an_unset_section_reads_as_the_defaults_for_a_turn_and_for_the_console(self):
        self.assertEqual(await memory_v2_settings.load(self.engine), MemoryV2Settings())
        async with self.sessions() as session:
            self.assertEqual(await memory_v2_settings.load(session), MemoryV2Settings())
        self.assertEqual(await memory_v2_settings.public(self.engine), {**DEFAULTS, "updated_at": None, "updated_by": None})

    async def test_the_console_round_trips_the_section(self):
        async with await self.client() as api:
            saved = await api.put("/admin/api/settings/memory-v2", json={
                "enabled": True, "personal_history_turns": 8, "sticky_seconds": 90, "recall_min_score": 0.6,
            })
            self.assertEqual(saved.status_code, 200, saved.text)
            body = saved.json()
            self.assertEqual(set(body), STAMPED)
            self.assertEqual(
                (body["enabled"], body["personal_history_turns"], body["sticky_seconds"], body["recall_min_score"]),
                (True, 8, 90, 0.6),
            )
            self.assertEqual(body["updated_by"], self.author)
            self.assertIsInstance(body["updated_at"], str)
            self.assertEqual((await api.get("/admin/api/settings/memory-v2")).json(), body)
            self.assertEqual((await api.get("/admin/api/settings")).json()["memory_v2"], body)

        self.assertEqual(await self.stored(), {
            **DEFAULTS, "enabled": True, "personal_history_turns": 8, "sticky_seconds": 90, "recall_min_score": 0.6,
        })
        memory_v2_settings.invalidate()
        self.assertEqual(
            await memory_v2_settings.load(self.engine),
            MemoryV2Settings(enabled=True, personal_history_turns=8, sticky_seconds=90, recall_min_score=0.6),
        )
        revisions = [
            revision for revision in await recent_settings_revisions(self.engine, limit=50)
            if revision["author"] == self.author
        ]
        self.assertEqual([revision["section"] for revision in revisions], ["memory_v2"])

    async def test_a_saved_section_is_refreshed_for_the_next_turn_at_once(self):
        self.assertFalse((await memory_v2_settings.load(self.engine)).enabled)
        await memory_v2_settings.save(self.engine, self.author, MemoryV2Settings(enabled=True))
        self.assertTrue((await memory_v2_settings.load(self.engine)).enabled)

    async def test_the_console_clamps_what_it_stores_and_refuses_what_it_cannot_read(self):
        async with await self.client() as api:
            clamped = await api.put("/admin/api/settings/memory-v2", json={
                "personal_history_turns": 99, "recall_min_score": 2.5, "sticky_seconds": -5, "recall_max_items": 40,
            })
            self.assertEqual(clamped.status_code, 200, clamped.text)
            self.assertEqual(
                tuple(clamped.json()[name] for name in (
                    "personal_history_turns", "recall_min_score", "sticky_seconds", "recall_max_items",
                )),
                (30, 1.0, 0, 20),
            )
            self.assertEqual((await self.stored())["personal_history_turns"], 30)
            self.assertEqual((await self.stored())["recall_max_items"], 20)
            refused = await api.put("/admin/api/settings/memory-v2", json={"personal_history_turns": "many"})
            self.assertEqual(refused.status_code, 422)

    async def test_only_an_administrator_reads_or_writes_the_switches(self):
        async with await self.client(role="user") as api:
            self.assertEqual((await api.get("/admin/api/settings/memory-v2")).status_code, 403)
            written = await api.put("/admin/api/settings/memory-v2", json={"enabled": True})
            self.assertEqual(written.status_code, 403)
        async with self.engine.connect() as connection:
            self.assertIsNone(await connection.scalar(
                text("SELECT value FROM settings WHERE key = 'memory_v2'"),
            ))

    async def test_load_keeps_the_switches_for_thirty_seconds(self):
        clock = [1_000.0]
        with patch("biflok.memory_v2_settings.monotonic", side_effect=lambda: clock[0]):
            await self.store({"sticky_seconds": 90})
            self.assertEqual((await memory_v2_settings.load(self.engine)).sticky_seconds, 90)
            await self.store({"sticky_seconds": 200})
            self.assertEqual((await memory_v2_settings.load(self.engine)).sticky_seconds, 90)
            clock[0] += 30
            self.assertEqual((await memory_v2_settings.load(self.engine)).sticky_seconds, 200)

    async def test_a_read_that_fails_keeps_the_switches_the_previous_turn_had(self):
        clock = [0.0]
        with patch("biflok.memory_v2_settings.monotonic", side_effect=lambda: clock[0]):
            await self.store({"enabled": True, "satellite_thread_turns": 4})
            self.assertTrue((await memory_v2_settings.load(self.engine)).enabled)
            clock[0] += 31
            await self.store({"enabled": False, "satellite_thread_turns": 9})
            with patch("biflok.memory_v2_settings.stored", down):
                with self.assertLogs("biflok.memory_v2_settings", level="WARNING"):
                    kept = await memory_v2_settings.load(self.engine)
            self.assertEqual(kept, MemoryV2Settings(enabled=True, satellite_thread_turns=4))
            self.assertEqual(
                await memory_v2_settings.load(self.engine), MemoryV2Settings(satellite_thread_turns=9),
            )

    async def test_a_failed_read_with_nothing_cached_reads_as_the_defaults(self):
        with patch("biflok.memory_v2_settings.stored", down):
            with self.assertLogs("biflok.memory_v2_settings", level="WARNING"):
                self.assertEqual(await memory_v2_settings.load(self.engine), MemoryV2Settings())
