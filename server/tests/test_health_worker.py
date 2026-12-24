"""HB-21b worker tick (05 §5.1): ensure_profile conditions, due slots, pause, dry-run,
kill switch, purge, delivery/phone feed. DB tests skip unless POSTGRES_DB is
biflok_tool_test and clean their people, jobs and principles afterwards."""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from unittest import mock
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import phone_feed
from biflok.db import database_url
from biflok.health import delivery, knowledge, models, routines, store, worker
from biflok.health.principles import BUILTIN_IDS
from biflok.settings_store import SecretBox
from fixtures.fake_healthhub import FakeHealthHub

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")


class _Encoder:
    """The fake memory encoder for document indexing tests (HB-23c)."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed(self, texts):
        self.texts.extend(texts)
        return [[0.01] * 384 for _ in texts]


@requires_database
class WorkerCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"hb21b-{uuid4().hex[:8]}"
        self.other = f"hb21b-{uuid4().hex[:8]}"
        self.fake = FakeHealthHub()
        self.box = SecretBox(Fernet.generate_key().decode())
        async with self.engine.begin() as connection:
            for key in (self.person, self.other):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) VALUES (:k, 'Worker', 'adult')"),
                    {"k": key})
        async with self.engine.connect() as connection:
            self.had_stub = await connection.scalar(text(
                "SELECT count(*) FROM health_principles WHERE id = 'mediterranean'")) or 0
            self.had_builtins = [r[0] for r in await connection.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(BUILTIN_IDS)})]
        self.addAsyncCleanup(self.cleanup)
        self.addCleanup(routines.HANDLERS.clear)

    async def cleanup(self):
        async with self.engine.begin() as connection:
            keys = [self.person, self.other]
            await connection.execute(text("DELETE FROM jobs WHERE owner = ANY(CAST(:k AS text[]))"),
                                     {"k": keys})
            await connection.execute(text("DELETE FROM people WHERE key = ANY(CAST(:k AS text[]))"),
                                     {"k": keys})
            if not self.had_stub:
                await connection.execute(text("DELETE FROM health_principles WHERE id = 'mediterranean'"))
            await connection.execute(text(
                "DELETE FROM health_principles WHERE kind='builtin' "
                "AND id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(BUILTIN_IDS), "kept": self.had_builtins})

    async def scalar(self, statement, **params):
        async with self.engine.connect() as connection:
            return await connection.scalar(text(statement), params)

    async def execute(self, statement, **params):
        async with self.engine.begin() as connection:
            await connection.execute(text(statement), params)

    async def add_account(self, person: str) -> int:
        async with self.engine.begin() as connection:
            return int(await connection.scalar(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'HH', CAST(:cfg AS jsonb), :sec) RETURNING id"),
                {"p": person, "cfg": json.dumps({"url": "https://health.example"}),
                 "sec": self.box.encrypt("healthhub-fixture-token")}))

    async def connect(self, person: str) -> None:
        account_id = await self.add_account(person)
        await store.ensure_profile(self.engine, person)
        await store.set_connection(self.engine, person, healthhub_account_id=account_id,
                                   healthhub_subject=f"@a:{person}")

    def state(self) -> SimpleNamespace:
        return SimpleNamespace(db=self.engine, secret_box=self.box, configured_tools=[],
                               health_transport=httpx.MockTransport(self.fake.handler))

    async def test_daily_once_timezone_next_day_and_no_handler_skips(self):
        await self.connect(self.person)
        await self.execute("UPDATE people SET timezone='Europe/Copenhagen' WHERE key=:p",
                           p=self.person)
        calls: list[str] = []

        async def stub(ctx):
            calls.append(ctx.person_key)
            return "Nudge"

        routines.register_handler("track_guard", stub)
        state = self.state()
        await worker.tick(state, now=datetime(2026, 12, 21, 11, 59, tzinfo=UTC))  # 12:59 CET
        assert calls == []
        await worker.tick(state, now=datetime(2026, 12, 21, 12, 0, tzinfo=UTC))  # 13:00 CET
        assert calls == [self.person]
        process_row = next(r for r in await store.list_routines(self.engine, self.person)
                           if r.routine == "track_guard")
        assert process_row.last_status == "ok"
        assert await self.scalar(
            "SELECT count(*) FROM health_routine_runs u JOIN health_routines r ON r.id=u.routine_id "
            "WHERE r.person_key=:p AND r.routine='track_guard' AND u.slot='2026-12-21' AND u.status='ok'",
            p=self.person) == 1
        await worker.tick(state, now=datetime(2026, 12, 21, 12, 30, tzinfo=UTC))
        assert calls == [self.person]  # same slot claimed once
        await worker.tick(state, now=datetime(2026, 12, 22, 12, 0, tzinfo=UTC))
        assert calls == [self.person, self.person]
        assert await self.scalar(
            "SELECT count(*) FROM health_routine_runs u JOIN health_routines r ON r.id=u.routine_id "
            "WHERE r.person_key=:p AND r.routine='morning' AND u.status='skipped'",
            p=self.person) >= 1

    async def test_failing_person_does_not_block_another(self):
        await self.connect(self.person)
        await self.connect(self.other)

        async def stub(ctx):
            if ctx.person_key == self.person:
                return routines.RoutineResult("failed", reason="boom")
            return "Good nudge"

        routines.register_handler("track_guard", stub)
        await worker.tick(self.state(), now=datetime(2026, 12, 21, 13, 0, tzinfo=UTC))
        statuses = {r.person_key: r.last_status for r in
                    await store.list_routines(self.engine, self.person) +
                    await store.list_routines(self.engine, self.other) if r.routine == "track_guard"}
        assert statuses == {self.person: "failed", self.other: "ok"}
        assert await self.scalar(
            "SELECT message FROM jobs WHERE owner=:p AND kind='health_message'", p=self.other
        ) == "Good nudge" + delivery.FULL_TEXT_NOTE

    async def test_three_failures_pause_alert_and_fourth_does_not_run(self):
        await self.connect(self.person)
        calls = 0

        async def fail(ctx):
            nonlocal calls
            calls += 1
            return routines.RoutineResult("failed", reason="boom")

        routines.register_handler("track_guard", fail)
        state = self.state()
        for day in (21, 22, 23):
            await worker.tick(state, now=datetime(2026, 12, day, 13, 0, tzinfo=UTC))
        track = next(r for r in await store.list_routines(self.engine, self.person)
                     if r.routine == "track_guard")
        assert calls == 3 and track.enabled is False
        assert track.failures == 3 and track.last_error == "boom"
        alert = "SELECT message FROM jobs WHERE owner=:p AND kind='health_message' AND message LIKE :m"
        assert await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message' AND message LIKE :m",
            p=self.person, m="Hale paused track_guard:%") == 1
        assert await self.scalar(alert, p=self.person, m="Hale paused track_guard:%") == (
            "Hale paused track_guard: boom")
        await worker.tick(state, now=datetime(2026, 12, 24, 13, 0, tzinfo=UTC))
        assert calls == 3  # paused routine does not run on the fourth day

    async def test_skipped_keeps_failure_streak_and_clears_last_error(self):
        await self.connect(self.person)
        outcome = {"value": "failed"}

        async def stub(ctx):
            if outcome["value"] == "failed":
                return routines.RoutineResult("failed", reason="boom")
            return routines.RoutineResult("skipped", reason="nothing today")

        routines.register_handler("track_guard", stub)
        state = self.state()
        await worker.tick(state, now=datetime(2026, 12, 21, 13, 0, tzinfo=UTC))
        outcome["value"] = "skipped"
        await worker.tick(state, now=datetime(2026, 12, 22, 13, 0, tzinfo=UTC))
        track = next(r for r in await store.list_routines(self.engine, self.person)
                     if r.routine == "track_guard")
        assert track.failures == 1 and track.last_status == "skipped"
        assert track.last_error is None  # HB-03 store semantics, pinned here

    async def test_dry_run_writes_nothing_and_fake_hub_is_read_only(self):
        await self.connect(self.person)
        await self.add_account(self.other)  # account without profile: dry tick must not insert
        calls = 0

        async def stub(ctx):
            nonlocal calls
            calls += 1
            client = await ctx.healthhub()
            await client.get_profile()
            return "Dry preview"

        routines.register_handler("track_guard", stub)
        state = self.state()
        with mock.patch.dict(os.environ, {"BIFLOK_HEALTH_DRY_RUN": "true"}):
            await worker.tick(state, now=datetime(2026, 12, 21, 13, 0, tzinfo=UTC))
        assert calls == 1 and self.fake.calls
        assert all(call["method"] == "GET" for call in self.fake.calls)
        assert await self.scalar(
            "SELECT count(*) FROM health_routine_runs u JOIN health_routines r ON r.id=u.routine_id "
            "WHERE r.person_key=:p", p=self.person) == 0
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 0
        track = next(r for r in await store.list_routines(self.engine, self.person)
                     if r.routine == "track_guard")
        assert track.last_status is None and track.last_run_at is None
        assert await self.scalar(
            "SELECT count(*) FROM health_profiles WHERE person_key=:p", p=self.other) == 0

    async def test_conditions_resolution_and_existing_row_reconciliation(self):
        await self.add_account(self.person)
        self.fake.profile = {"want_morning_brief": True, "want_evening_review": False}
        self.fake.cycle_settings = {"period_tracking_active": True}
        state = self.state()
        state.lifehub_has_data = True
        await worker.tick(state, now=datetime(2026, 12, 21, 0, 0, tzinfo=UTC))
        rows = {r.routine: r for r in await store.list_routines(self.engine, self.person)}
        assert rows["morning"].enabled is True and rows["evening"].enabled is False
        assert rows["cycle"].enabled is True and rows["lifehub_insights"].enabled is True
        assert rows["journal_summary"].enabled is False and rows["track_guard"].enabled is True
        await store.update_routine(self.engine, self.person, "cycle",
                                   models.RoutineUpdate(version=rows["cycle"].version, enabled=False))
        self.fake.profile = {"want_morning_brief": False, "want_evening_review": True}
        await worker.tick(state, now=datetime(2026, 12, 21, 0, 1, tzinfo=UTC))
        rows = {r.routine: r for r in await store.list_routines(self.engine, self.person)}
        assert rows["morning"].enabled is False and rows["morning"].version > 1
        assert rows["cycle"].enabled is False  # never auto-enables a user-disabled routine

    async def test_a_healthhub_outage_never_disables_a_routine(self):
        await self.add_account(self.person)
        self.fake.profile = {"want_morning_brief": True, "want_evening_review": True}
        self.fake.cycle_settings = {"period_tracking_active": True}
        names = ("morning", "evening", "cycle")

        def unreachable(request):
            raise httpx.ConnectError("down")

        def slow(request):
            raise httpx.ReadTimeout("slow")

        async def enabled():
            rows = {r.routine: r for r in await store.list_routines(self.engine, self.person)}
            return {name: (rows[name].enabled, rows[name].version) for name in names}

        state = self.state()
        now = datetime(2026, 12, 21, 0, 0, tzinfo=UTC)
        await worker.tick(state, now=now)
        start = await enabled()
        assert all(on for on, _ in start.values())
        answers = [unreachable, slow, *(
            lambda request, status=status: httpx.Response(status, json={}) for status in (401, 403, 500, 503)),
            lambda request: httpx.Response(200, json={}), lambda request: httpx.Response(200, text="<html>")]
        for number, answer in enumerate(answers, 1):
            state.health_transport = httpx.MockTransport(answer)
            await worker.tick(state, now=now + timedelta(minutes=number))
            assert await enabled() == start, f"answer {number}"
        # An account that cannot be opened is not a no either.
        broken = self.state()
        broken.secret_box = SecretBox(Fernet.generate_key().decode())
        await worker.tick(broken, now=now + timedelta(minutes=20))
        assert await enabled() == start
        # Back up, HealthHub's own no still counts, "not applicable" included.
        def answered_no(request):
            if request.url.path.endswith("/cycle/settings"):
                return httpx.Response(403, json={"error": {"code": "not_applicable", "message": "no"}})
            return httpx.Response(200, json={"want_morning_brief": False, "want_evening_review": True})

        state.health_transport = httpx.MockTransport(answered_no)
        await worker.tick(state, now=now + timedelta(minutes=30))
        assert {name: on for name, (on, _) in (await enabled()).items()} == {
            "morning": False, "evening": True, "cycle": False}

    async def test_a_routine_nothing_can_check_stays_as_the_person_set_it(self):
        await self.add_account(self.person)
        state = self.state()
        now = datetime(2026, 12, 21, 0, 0, tzinfo=UTC)
        await worker.tick(state, now=now)
        for name in ("journal_summary", "lifehub_insights"):
            row = next(r for r in await store.list_routines(self.engine, self.person) if r.routine == name)
            assert row.enabled is False
            await store.update_routine(self.engine, self.person, name,
                                       models.RoutineUpdate(version=row.version, enabled=True))
        state.lifehub_has_data = False
        await worker.tick(state, now=now + timedelta(minutes=1))
        rows = {r.routine: r.enabled for r in await store.list_routines(self.engine, self.person)}
        assert rows["journal_summary"] is True and rows["lifehub_insights"] is False

    async def test_healthhub_is_asked_only_for_conditions_that_still_decide_something(self):
        await self.add_account(self.person)
        self.fake.profile = {"want_morning_brief": True, "want_evening_review": False}
        self.fake.cycle_settings = {"period_tracking_active": True}
        state = self.state()

        def asked(path):
            return [call for call in self.fake.calls if call["path"].endswith(path)]

        await worker.tick(state, now=datetime(2026, 12, 21, 0, 0, tzinfo=UTC))
        assert asked("/cycle/settings")  # no rows yet: the condition is the default
        for name in ("cycle", "morning"):
            assert await worker.open_conditions(self.engine, self.person) >= {name}
            row = next(r for r in await store.list_routines(self.engine, self.person)
                       if r.routine == name)
            assert row.enabled is True
            await store.update_routine(self.engine, self.person, name,
                                       models.RoutineUpdate(version=row.version, enabled=False))
            before = len(asked("/cycle/settings"))
            await worker.tick(state, now=datetime(2026, 12, 21, 0, 1, tzinfo=UTC))
            assert len(asked("/cycle/settings")) == before
        assert await worker.open_conditions(self.engine, self.person) == set()

    async def test_delivery_message_md_truncated_job_and_feed_current_delivery(self):
        await self.connect(self.person)
        text_value = "X" * 1200

        async def stub(ctx):
            return text_value

        routines.register_handler("track_guard", stub)
        state = self.state()
        now = datetime(2026, 12, 21, 13, 0, tzinfo=UTC)
        await worker.tick(state, now=now)
        entries, _ = await store.list_activity(self.engine, self.person, limit=100)
        track = next(r for r in await store.list_routines(self.engine, self.person)
                     if r.routine == "track_guard")
        ok_run = next(e.run for e in entries
                      if e.routine == "track_guard" and e.run.status == "ok")
        assert ok_run.message_md == text_value and ok_run.job_id is not None
        job_msg = await self.scalar("SELECT message FROM jobs WHERE id=:id", id=ok_run.job_id)
        assert job_msg == text_value[:950] + delivery.FULL_TEXT_NOTE and len(job_msg) <= 1000
        await store.update_routine(self.engine, self.person, "track_guard",
                                   models.RoutineUpdate(version=track.version, delivery="inbox"))
        feed = await phone_feed.feed(self.engine, self.person, is_admin=False,
                                     after=now - timedelta(days=1))
        assert any(item["kind"] == "health" and item["id"] == f"health:{ok_run.id}"
                   for item in feed["items"])
        track = next(r for r in await store.list_routines(self.engine, self.person)
                     if r.routine == "track_guard")
        await store.update_routine(self.engine, self.person, "track_guard",
                                   models.RoutineUpdate(version=track.version, delivery="notify"))
        feed = await phone_feed.feed(self.engine, self.person, is_admin=False,
                                     after=now - timedelta(days=1))
        assert not any(item["kind"] == "health" for item in feed["items"])

    async def test_purge_keeps_recent_and_deletes_old_runs(self):
        await self.connect(self.person)
        row = next(r for r in await store.list_routines(self.engine, self.person)
                   if r.routine == "track_guard")
        old = datetime(2026, 1, 1, 13, 0, tzinfo=UTC)
        old_run = await store.claim_slot(self.engine, row.id, "2026-01-01", now=old)
        await store.finish_run(self.engine, old_run, "ok", message_md="Old", now=old)
        await worker.tick(self.state(), now=datetime(2026, 12, 21, 13, 0, tzinfo=UTC))
        assert await self.scalar(
            "SELECT count(*) FROM health_routine_runs WHERE id=:id", id=old_run) == 0

    async def test_kill_switch_exits_immediately(self):
        await self.connect(self.person)
        called = False

        async def stub(ctx):
            nonlocal called
            called = True
            return "Nope"

        routines.register_handler("track_guard", stub)
        stopping = asyncio.Event()
        with mock.patch.dict(os.environ, {"BIFLOK_HEALTH_DISABLED": "true"}):
            await asyncio.wait_for(worker.run(self.engine, stopping, self.state()), timeout=1)
        assert called is False

    async def test_concurrent_ticks_claim_a_slot_once(self):
        await self.connect(self.person)
        calls = 0

        async def slow(ctx):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)
            return "Once"

        routines.register_handler("track_guard", slow)
        state = self.state()
        now = datetime(2026, 12, 21, 13, 0, tzinfo=UTC)
        await asyncio.gather(worker.tick(state, now=now), worker.tick(state, now=now))
        assert calls == 1

    async def add_document(self, title: str, text: str = "Olive oil and legumes",
                           *, order: int | None = None) -> models.HealthDocument:
        document = await store.create_document(
            self.engine, self.person, title=title, mime="text/plain",
            text_content=text, bytes_=len(text))
        if order is not None:
            await self.execute(
                "UPDATE health_documents SET created_at = "
                "TIMESTAMPTZ '2020-01-01 00:00:00+00' + CAST(:order AS integer) * interval '1 second' "
                "WHERE id = :id", order=order, id=document.id)
        return document

    async def document(self, document_id: int) -> models.HealthDocument:
        return next(d for d in await store.list_documents(self.engine, self.person)
                    if d.id == document_id)

    async def test_documents_indexed_three_per_tick_oldest_first(self):
        documents = [await self.add_document(f"hb23c-{i}", order=i) for i in range(5)]
        encoder = _Encoder()
        state = self.state()
        state.health_encoder = encoder
        now = datetime(2026, 12, 21, 13, 0, tzinfo=UTC)
        first = await worker.tick(state, now=now)
        assert first["documents"] == 3
        assert [(await self.document(d.id)).status for d in documents] == [
            "indexed", "indexed", "indexed", "pending", "pending"]
        second = await worker.tick(state, now=now)
        assert second["documents"] == 2
        assert [(await self.document(d.id)).status for d in documents] == ["indexed"] * 5
        assert encoder.texts

    async def test_document_indexing_without_encoder_keeps_pending_with_error(self):
        document = await self.add_document("hb23c-no-encoder")
        state = self.state()
        result = await worker.tick(state, now=datetime(2026, 12, 21, 13, 0, tzinfo=UTC))
        assert result["documents"] == 0
        stored = await self.document(document.id)
        assert (stored.status, stored.error, stored.chunk_count) == (
            "pending", "embedding model unavailable", 0)
        assert await store.list_chunks(self.engine, document.id) == []

        async def broken_loader():
            raise RuntimeError("no model")

        state.health_encoder = broken_loader
        await worker.tick(state, now=datetime(2026, 12, 21, 13, 1, tzinfo=UTC))
        stored = await self.document(document.id)
        assert (stored.status, stored.error) == ("pending", "embedding model unavailable")

    async def test_document_indexing_with_workspace_encoder_indexes_chunks(self):
        document = await self.add_document("hb23c-encoded", text="Olive oil.\n\nLegumes and fish.")
        encoder = _Encoder()
        state = self.state()

        async def loader():
            return encoder

        state.health_encoder = loader
        result = await worker.tick(state, now=datetime(2026, 12, 21, 13, 0, tzinfo=UTC))
        assert result["documents"] == 1
        stored = await self.document(document.id)
        chunks = await store.list_chunks(self.engine, document.id)
        assert stored.status == "indexed" and stored.error is None
        assert stored.chunk_count == len(chunks) > 0
        assert [c.text for c in chunks] == encoder.texts == knowledge.chunk_text(document.text)

    async def test_extraction_failed_document_is_left_untouched(self):
        broken = await knowledge.ingest_upload(
            self.engine, self.person, title="hb23c-broken", mime="application/pdf",
            data=b"%PDF-1.4 private notes")
        assert broken.status == "failed"
        state = self.state()
        state.health_encoder = _Encoder()
        await worker.tick(state, now=datetime(2026, 12, 21, 13, 0, tzinfo=UTC))
        stored = await self.document(broken.id)
        assert (stored.status, stored.error, stored.chunk_count) == (
            "failed", knowledge.ERROR_UNREADABLE_PDF, 0)
        assert await store.list_chunks(self.engine, broken.id) == []
        state.health_encoder = None
        await worker.tick(state, now=datetime(2026, 12, 21, 13, 1, tzinfo=UTC))
        stored = await self.document(broken.id)
        assert (stored.status, stored.error) == ("failed", knowledge.ERROR_UNREADABLE_PDF)

    async def test_dry_run_document_indexing_writes_nothing(self):
        document = await self.add_document("hb23c-dry")
        encoder = _Encoder()
        state = self.state()
        state.health_encoder = encoder
        with mock.patch.dict(os.environ, {"BIFLOK_HEALTH_DRY_RUN": "true"}):
            result = await worker.tick(state, now=datetime(2026, 12, 21, 13, 0, tzinfo=UTC))
        assert result["documents"] == 0
        stored = await self.document(document.id)
        assert (stored.status, stored.error, stored.chunk_count) == ("pending", None, 0)
        assert encoder.texts == [] and await store.list_chunks(self.engine, document.id) == []


if __name__ == "__main__":
    unittest.main()
