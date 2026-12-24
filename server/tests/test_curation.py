"""The curation schedule, its run bookkeeping and the worker curation pass."""

from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from uuid import uuid4

import httpx
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import admin, auth
from biflok.api import create_app
from biflok.curation import (
    CurationSettings,
    claim_due,
    curation_pass,
    due,
    parse_stamp,
    public_curation,
    read_curation,
    record_run,
    save_curation,
)
from fastapi import HTTPException

from biflok.db import database_url
from biflok.memory import Memory, MemoryStore, NewMemory
from biflok.settings_store import recent_settings_revisions

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
PUBLIC_FIELDS = {
    "enabled", "interval_hours", "last_run_at", "removed", "decisions", "updated_at", "updated_by",
}


class CurationSettingsTests(unittest.TestCase):
    def test_the_schedule_is_off_once_a_day_by_default(self):
        settings = CurationSettings()
        self.assertFalse(settings.enabled)
        self.assertEqual(settings.interval_hours, 24)

    def test_the_interval_lies_between_one_hour_and_a_week(self):
        for interval in (1, 12, 168):
            self.assertEqual(CurationSettings(interval_hours=interval).interval_hours, interval)
        for interval in (0, -1, 169, 10_000):
            with self.assertRaises(ValidationError, msg=interval):
                CurationSettings(interval_hours=interval)

    def test_the_interval_must_be_a_whole_number_of_hours(self):
        for interval in (1.5, None, "", "half a day"):
            with self.assertRaises(ValidationError, msg=interval):
                CurationSettings(interval_hours=interval)

    def test_unknown_fields_are_refused(self):
        with self.assertRaises(ValidationError):
            CurationSettings(enabled=True, interval_hours=12, person="fixture-adult")
        with self.assertRaises(ValidationError):
            CurationSettings(extra_field=True)


class CurationScopeTests(unittest.TestCase):
    def test_no_person_and_a_blank_person_both_mean_the_whole_household(self):
        for named in (None, "", "   "):
            self.assertIsNone(admin.curation_scope(named))

    def test_a_person_key_is_curated_on_its_own(self):
        for named, expected in (("hugo", "hugo"), (" hugo ", "hugo"), ("person:hugo", "person:hugo")):
            self.assertEqual(admin.curation_scope(named), expected)

    def test_something_that_is_not_a_person_key_is_refused(self):
        for named in ("Hugo", "hugo!", "two people"):
            with self.assertRaises(HTTPException) as raised:
                admin.curation_scope(named)
            self.assertEqual(raised.exception.status_code, 422)


class DueTests(unittest.TestCase):
    def test_a_disabled_schedule_never_runs(self):
        disabled = CurationSettings(enabled=False)
        self.assertFalse(due(disabled, None, NOW))
        self.assertFalse(due(disabled, NOW - timedelta(days=400), NOW))

    def test_a_schedule_that_never_ran_is_due(self):
        self.assertTrue(due(CurationSettings(enabled=True), None, NOW))

    def test_the_interval_boundary_counts_as_due(self):
        settings = CurationSettings(enabled=True, interval_hours=6)
        self.assertTrue(due(settings, NOW - timedelta(hours=6), NOW))
        self.assertFalse(due(settings, NOW - timedelta(hours=6) + timedelta(seconds=1), NOW))
        self.assertTrue(due(settings, NOW - timedelta(hours=7), NOW))

    def test_a_stamp_from_the_future_is_due(self):
        settings = CurationSettings(enabled=True, interval_hours=24)
        self.assertTrue(due(settings, NOW + timedelta(hours=1), NOW))
        self.assertTrue(due(settings, NOW + timedelta(days=30), NOW))

    def test_a_stored_stamp_is_read_back_and_anything_else_is_never_run(self):
        self.assertEqual(parse_stamp(NOW.isoformat()), NOW)
        self.assertEqual(parse_stamp("2026-01-01T00:00:00"), NOW)
        for value in (None, 0, {}, "", "not a timestamp"):
            self.assertIsNone(parse_stamp(value), value)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class CurationDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.author = f"curation-fixture-{uuid4()}"
        self.person = f"curation-fixture-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.store = MemoryStore(self.engine)
        self.now = datetime.now(timezone.utc)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_rows)
        await self.clear()

    async def clear(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key IN ('curation', 'curation_state')"))

    async def remove_rows(self):
        await self.clear()
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM settings_revisions WHERE author = :author"), {"author": self.author},
            )
            for table in ("memory_events", "memories"):
                await connection.execute(
                    text(f"DELETE FROM {table} WHERE person LIKE :prefix"), {"prefix": f"{self.person}%"},
                )

    async def enable(self, *, enabled: bool = True, interval_hours: int = 24) -> dict:
        return await save_curation(
            self.engine, self.author, CurationSettings(enabled=enabled, interval_hours=interval_hours),
        )

    async def remember(self, content: str, *, category: str = "fact", importance: float = 0.5) -> Memory:
        return await self.store.remember(
            NewMemory(category=category, content=content, importance=importance), person=self.person,
        )

    async def state(self) -> dict | None:
        async with self.engine.connect() as connection:
            return await connection.scalar(
                text("SELECT value FROM settings WHERE key = 'curation_state'"),
            )

    async def my_revisions(self) -> list[dict]:
        revisions = await recent_settings_revisions(self.engine, limit=50)
        return [revision for revision in revisions if revision["author"] == self.author]

    async def test_an_unset_section_reads_as_configured_off(self):
        self.assertEqual(await public_curation(self.engine), {
            "enabled": False,
            "interval_hours": 24,
            "last_run_at": None,
            "removed": 0,
            "decisions": 0,
            "updated_at": None,
            "updated_by": None,
        })
        self.assertEqual(await read_curation(self.engine), CurationSettings())

    async def test_saving_appends_a_revision_and_the_public_view_stays_small(self):
        saved = await self.enable(interval_hours=6)
        self.assertEqual(set(saved), PUBLIC_FIELDS)
        self.assertEqual((saved["enabled"], saved["interval_hours"]), (True, 6))
        self.assertIsNone(saved["last_run_at"])
        self.assertEqual((saved["removed"], saved["decisions"]), (0, 0))
        self.assertEqual(saved["updated_by"], self.author)
        self.assertIsInstance(saved["updated_at"], str)
        self.assertEqual(await public_curation(self.engine), saved)
        async with self.engine.connect() as connection:
            stored = await connection.scalar(text("SELECT value::text FROM settings WHERE key = 'curation'"))
        self.assertEqual(json.loads(stored), {"enabled": True, "interval_hours": 6})
        self.assertEqual(await read_curation(self.engine), CurationSettings(enabled=True, interval_hours=6))
        revisions = await self.my_revisions()
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0]["section"], "curation")
        self.assertEqual(set(revisions[0]), {"id", "created_at", "author", "section"})

    async def test_a_saved_run_stays_visible_after_the_schedule_changes(self):
        await self.enable()
        self.assertTrue(await claim_due(self.engine, now=self.now))
        await record_run(self.engine, removed=1, decisions=2)
        saved = await self.enable(enabled=False, interval_hours=12)
        self.assertFalse(saved["enabled"])
        self.assertEqual(saved["interval_hours"], 12)
        self.assertEqual(saved["last_run_at"], self.now.isoformat())
        self.assertEqual((saved["removed"], saved["decisions"]), (1, 2))
        self.assertEqual(saved["updated_by"], self.author)
        self.assertEqual((await self.state())["last_run_at"], self.now.isoformat())

    async def test_an_unreadable_schedule_reads_as_the_defaults_with_one_warning(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO settings (key, value, updated_by)
                VALUES ('curation', CAST(:value AS jsonb), :author)
            """), {"value": json.dumps({"enabled": "perhaps", "interval_hours": 500}), "author": self.author})
        with self.assertLogs("biflok.curation", level="WARNING") as logged:
            settings = await read_curation(self.engine)
        self.assertEqual(settings, CurationSettings())
        self.assertEqual(len(logged.records), 1)
        self.assertFalse((await public_curation(self.engine))["enabled"])

    async def test_claim_due_holds_the_interval_and_releases_the_next_run(self):
        await self.enable(interval_hours=24)
        self.assertTrue(await claim_due(self.engine, now=self.now))
        state = await self.state()
        self.assertEqual(parse_stamp(state["last_run_at"]), self.now)
        self.assertFalse(await claim_due(self.engine))
        self.assertFalse(await claim_due(self.engine, now=self.now + timedelta(hours=23, minutes=59)))
        self.assertTrue(await claim_due(self.engine, now=self.now + timedelta(hours=24)))
        self.assertFalse(await claim_due(self.engine, now=self.now + timedelta(hours=24)))
        self.assertTrue(await claim_due(self.engine, now=self.now + timedelta(hours=48)))

    async def test_a_claimed_run_survives_a_later_counter_update(self):
        await self.enable()
        self.assertTrue(await claim_due(self.engine, now=self.now))
        await record_run(self.engine, removed=4, decisions=5)
        state = await self.state()
        self.assertEqual(parse_stamp(state["last_run_at"]), self.now)
        self.assertEqual((state["removed"], state["decisions"]), (4, 5))
        self.assertFalse(await claim_due(self.engine, now=self.now + timedelta(hours=1)))

    async def test_a_disabled_schedule_claims_and_curates_nothing(self):
        await self.enable(enabled=False)
        self.assertFalse(await claim_due(self.engine, now=self.now))
        self.assertIsNone(await self.state())
        self.assertEqual(await curation_pass(self.engine), {"ran": False})
        self.assertIsNone(await self.state())

    async def test_curation_pass_removes_a_duplicate_and_records_the_run(self):
        keep = await self.remember("Prefers oat milk", category="preference", importance=0.8)
        duplicate = await self.remember(" prefers  OAT   milk ", category="preference", importance=0.3)
        await self.enable()
        result = await curation_pass(self.engine)
        self.assertTrue(result["ran"])
        self.assertGreaterEqual(result["removed"], 1)
        self.assertGreaterEqual(result["decisions"], result["removed"])
        self.assertEqual([memory.id for memory in await self.store.live(self.person)], [keep.id])
        curate = [event for event in await self.store.events(self.person) if event.kind == "curate"]
        self.assertIn(
            (duplicate.id, {"kind": "duplicate", "reason": "duplicate_content"}),
            [(event.memory_id, event.detail) for event in curate],
        )
        state = await self.state()
        self.assertEqual((state["removed"], state["decisions"]), (result["removed"], result["decisions"]))
        self.assertIsNotNone(parse_stamp(state["last_run_at"]))
        self.assertEqual(await curation_pass(self.engine), {"ran": False})

    async def test_a_stale_low_importance_memory_goes_and_a_fresh_one_stays(self):
        stale = await self.remember("alpha fixture", category="event", importance=0.1)
        fresh = await self.remember("beta fixture", category="event", importance=0.1)
        sharp = await self.remember("gamma fixture", category="event", importance=0.9)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE memories SET source = 'learned', created_at = now() - interval '181 days', updated_at = now() - interval '181 days'
                WHERE id = ANY(CAST(:ids AS bigint[]))
            """), {"ids": [stale.id, sharp.id]})
        await self.enable()
        result = await curation_pass(self.engine)
        self.assertTrue(result["ran"])
        self.assertGreaterEqual(result["removed"], 1)
        live = {memory.id for memory in await self.store.live(self.person)}
        self.assertNotIn(stale.id, live)
        self.assertEqual(live, {fresh.id, sharp.id})
        state = await self.state()
        self.assertEqual((state["removed"], state["decisions"]), (result["removed"], result["decisions"]))


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class CurationRouteTests(unittest.IsolatedAsyncioTestCase):
    """Run now curates the whole household, or one person when a key is named."""

    async def asyncSetUp(self):
        self.person = f"curate-route-{uuid4()}"
        self.other = f"curate-route-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.store = MemoryStore(self.engine)
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": "curation-run",
                                                                    "role": "admin"}
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_rows)

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            for table in ("memory_events", "memories"):
                await connection.execute(
                    text(f"DELETE FROM {table} WHERE person IN (:person, :other)"),
                    {"person": self.person, "other": self.other},
                )

    async def a_duplicate(self, person: str, content: str) -> None:
        """One memory and its duplicate, the way two turns leave them behind."""
        for text_written, importance in ((content, 0.9), (content.upper(), 0.2)):
            await self.store.remember(
                NewMemory(category="fact", content=text_written, importance=importance), person=person,
            )

    async def curate(self, path: str) -> tuple[int, dict]:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://console.test") as api:
            answer = await api.post(path)
        return answer.status_code, answer.json()

    async def test_run_now_with_no_person_curates_the_whole_household(self):
        await self.a_duplicate(self.person, "Prefers oat milk")
        await self.a_duplicate(self.other, "Likes rye bread")
        status, body = await self.curate("/admin/api/memories/curate")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(body["removed"], 2)
        self.assertEqual((len(await self.store.live(self.person)), len(await self.store.live(self.other))),
                         (1, 1))

    async def test_a_blank_person_is_the_household_the_console_can_always_send(self):
        await self.a_duplicate(self.person, "Prefers oat milk")
        status, body = await self.curate("/admin/api/memories/curate?person=")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(body["removed"], 1)
        self.assertEqual(len(await self.store.live(self.person)), 1)

    async def test_run_now_for_one_person_leaves_everybody_else_alone(self):
        await self.a_duplicate(self.person, "Prefers oat milk")
        await self.a_duplicate(self.other, "Likes rye bread")
        status, body = await self.curate(f"/admin/api/memories/curate?person={self.person}")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(body["removed"], 1)
        self.assertEqual((len(await self.store.live(self.person)), len(await self.store.live(self.other))),
                         (1, 2))
