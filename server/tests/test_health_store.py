"""Health store (HB-03): ensure_profile, version locks, slot claims, partner visibility, purge.

DB-backed tests against the disposable test database; they skip unless POSTGRES_DB is
``biflok_tool_test``. Each test uses unique person keys and deletes them afterwards (the
health_* rows cascade), and restores the shared ``mediterranean`` stub row it may have
created — no other state is touched. No network: fakes are not needed, the store is SQL only.
"""

from __future__ import annotations

import os
import re
import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.health import models, store
from biflok.health.principles import BUILTIN_IDS

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)


@requires_database
class StoreCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"hb3-{uuid4().hex[:8]}"
        self.other = f"hb3-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            for key in (self.person, self.other):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) VALUES (:k, 'Store', 'adult')"),
                    {"k": key})
        async with self.engine.connect() as connection:
            self.had_stub = await connection.scalar(text(
                "SELECT count(*) FROM health_principles WHERE id = 'mediterranean'")) or 0
            # Household-corpus documents (person_key NULL) do not cascade on person
            # delete, so snapshot them and restore the table in cleanup.
            self.keep_docs = {row[0] for row in await connection.execute(text(
                "SELECT id FROM health_documents WHERE person_key IS NULL"))}
            # ensure_profile seeds every built-in (HB-12): remember which already existed.
            self.had_builtins = [row[0] for row in await connection.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(BUILTIN_IDS)})]
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                {"keys": [self.person, self.other]})
            await connection.execute(text(
                "DELETE FROM health_documents WHERE person_key IS NULL "
                "AND id <> ALL(CAST(:keep AS bigint[]))"), {"keep": list(self.keep_docs)})
            if not self.had_stub:
                await connection.execute(text(
                    "DELETE FROM health_principles WHERE id = 'mediterranean'"))
            await connection.execute(text(
                "DELETE FROM health_principles WHERE kind = 'builtin' "
                "AND id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(BUILTIN_IDS), "kept": self.had_builtins})

    async def scalar(self, statement, **params):
        async with self.engine.connect() as connection:
            return await connection.scalar(text(statement), params)

    async def execute(self, statement, **params):
        async with self.engine.begin() as connection:
            await connection.execute(text(statement), params)

    async def routine(self, name="morning"):
        await store.ensure_profile(self.engine, self.person)
        return next(r for r in await store.list_routines(self.engine, self.person)
                    if r.routine == name)

    async def test_ensure_profile_is_idempotent_and_uses_the_model_defaults(self):
        first = await store.ensure_profile(self.engine, self.person)
        again = await store.ensure_profile(self.engine, self.person)
        assert first.person_key == again.person_key == self.person
        assert first.version == 1
        routines = await store.list_routines(self.engine, self.person)
        assert len(routines) == len(models.ROUTINE_DEFAULTS) == 15
        for row in routines:
            default = models.ROUTINE_DEFAULTS[row.routine]
            assert (row.enabled, row.at_time, row.weekday, row.delivery) == (
                default.enabled, default.at_time, default.weekday, default.delivery), row.routine
            assert row.config == {} and row.version == 1
        assert await self.scalar("SELECT count(*) FROM health_profiles WHERE person_key = :p",
                                 p=self.person) == 1
        assert await self.scalar("SELECT count(*) FROM health_routines WHERE person_key = :p",
                                 p=self.person) == 15
        active = (await store.list_principles(self.engine, self.person))[1]
        assert [(a.principle_id, a.position, a.strictness) for a in active] == [
            ("mediterranean", 0, "firm")]

    async def test_ensure_profile_keeps_an_existing_active_set_and_takes_conditions(self):
        pack = await store.create_principle(self.engine, self.person, models.PrincipleCreate(
            title="Mine", category="diet"))
        await store.set_active_principles(self.engine, self.person, [
            models.ActivePrincipleInput(principle_id=pack.id, position=0)])
        await store.ensure_profile(self.engine, self.person)
        active = (await store.list_principles(self.engine, self.person))[1]
        assert [a.principle_id for a in active] == [pack.id]  # no mediterranean added
        other = await store.ensure_profile(self.engine, self.other, conditions={"morning": False})
        assert other.person_key == self.other
        morning = next(r for r in await store.list_routines(self.engine, self.other)
                       if r.routine == "morning")
        assert morning.enabled is False
        with self.assertRaises(ValueError):
            await store.ensure_profile(self.engine, self.other, conditions={"brunch": True})

    async def test_mediterranean_activation_is_first_ensure_only(self):
        # Lead ruling (HB-03 review): the default active set is written only when
        # ensure_profile creates the profile row — a re-ensure never re-adds it, so an
        # explicit clear-all in the console is not undone by the worker's next tick
        # (HB-21 calls ensure_profile for every healthhub person on every tick).
        await store.ensure_profile(self.engine, self.person)
        await store.ensure_profile(self.engine, self.person)  # a re-ensure adds no duplicates
        active = (await store.list_principles(self.engine, self.person))[1]
        assert [(a.principle_id, a.position, a.strictness) for a in active] == [
            ("mediterranean", 0, "firm")]  # a fresh person gets the default on first ensure
        await store.set_active_principles(self.engine, self.person, [])
        assert (await store.list_principles(self.engine, self.person))[1] == []
        await store.ensure_profile(self.engine, self.person)  # the worker's next tick
        assert (await store.list_principles(self.engine, self.person))[1] == []  # clear-all sticks

    async def test_profile_update_version_conflict(self):
        await store.ensure_profile(self.engine, self.person)
        updated = await store.update_profile(self.engine, self.person, models.ProfileUpdate(
            version=1, notes="coach me gently", coach_tone="gentle"))
        assert updated is not None and updated.version == 2 and updated.coach_tone == "gentle"
        with self.assertRaises(store.VersionConflict):
            await store.update_profile(self.engine, self.person, models.ProfileUpdate(
                version=1, notes="stale"))
        assert await store.update_profile(self.engine, "hb3-nobody", models.ProfileUpdate(
            version=1, notes="x")) is None
        with self.assertRaises(ValueError):
            await store.update_profile(self.engine, self.person, models.ProfileUpdate(
                version=2, want_morning_brief=True))

    async def test_set_connection_stores_the_test_outcome(self):
        await store.ensure_profile(self.engine, self.person)
        async with self.engine.begin() as connection:
            account = await connection.scalar(text(
                "INSERT INTO person_accounts (person_key, kind, label) "
                "VALUES (:p, 'healthhub', 'HH') RETURNING id"), {"p": self.person})
        linked = await store.set_connection(self.engine, self.person,
                                           healthhub_account_id=account,
                                           healthhub_subject="@a:example.test")
        assert linked is not None and linked.healthhub_account_id == account
        assert linked.healthhub_subject == "@a:example.test"
        assert linked.version == 1  # a system write does not bump the version
        kept = await store.set_connection(self.engine, self.person)  # None keeps stored values
        assert kept is not None and kept.healthhub_subject == "@a:example.test"
        assert await store.set_connection(self.engine, "hb3-nobody") is None
        assert self.person in {p.person_key for p in await store.list_connected_profiles(self.engine)}

    async def test_profiles_with_rooms_ignores_enabled_and_connection(self):
        await store.ensure_profile(self.engine, self.person)
        await store.ensure_profile(self.engine, self.other)
        await self.execute(
            "UPDATE health_profiles SET matrix_room = '!health:test', enabled = false "
            "WHERE person_key = :person", person=self.person)
        rooms = {p.person_key: p for p in await store.list_profiles_with_rooms(self.engine)}
        assert rooms[self.person].matrix_room == "!health:test"
        assert rooms[self.person].enabled is False
        assert self.other not in rooms
        assert self.person not in {
            p.person_key for p in await store.list_connected_profiles(self.engine)}
        await self.execute("UPDATE health_profiles SET enabled = true WHERE person_key = :person",
                           person=self.person)
        rooms = {p.person_key: p for p in await store.list_profiles_with_rooms(self.engine)}
        assert self.person in rooms
        assert self.person not in {
            p.person_key for p in await store.list_connected_profiles(self.engine)}

    async def test_routine_update_version_conflict_and_config_validation(self):
        row = await self.routine("morning")
        updated = await store.update_routine(self.engine, self.person, "morning",
                                             models.RoutineUpdate(version=row.version, enabled=False))
        assert updated is not None and updated.enabled is False and updated.version == 2
        with self.assertRaises(store.VersionConflict):
            await store.update_routine(self.engine, self.person, "morning", models.RoutineUpdate(
                version=row.version, enabled=True))
        with self.assertRaises(ValueError):
            await store.update_routine(self.engine, self.person, "morning", models.RoutineUpdate(
                version=2, config={"bogus": 1}))
        configured = await store.update_routine(self.engine, self.person, "cycle",
                                                models.RoutineUpdate(version=1, config={"auto_log": False}))
        assert configured is not None and configured.config == {"auto_log": False}
        with self.assertRaises(ValueError):
            await store.update_routine(self.engine, self.person, "brunch", models.RoutineUpdate(version=1))

    async def test_claim_slot_once_then_stale_reclaim(self):
        row = await self.routine()
        now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
        run_id = await store.claim_slot(self.engine, row.id, "2026-12-20", now=now)
        assert run_id is not None
        assert await store.claim_slot(self.engine, row.id, "2026-12-20", now=now) is None  # 2nd claim
        assert await store.claim_slot(self.engine, row.id, "2026-12-21", now=now) is not None
        # Boundary (03 §3.2: stale means running > 15 min): exactly 15 min old is not stale.
        await self.execute("UPDATE health_routine_runs SET started_at = :at WHERE id = :id",
                           at=now - timedelta(minutes=15), id=run_id)
        assert await store.claim_slot(self.engine, row.id, "2026-12-20", now=now) is None
        await self.execute("UPDATE health_routine_runs SET started_at = :at WHERE id = :id",
                           at=now - timedelta(minutes=15, seconds=1), id=run_id)
        assert await store.claim_slot(self.engine, row.id, "2026-12-20", now=now) == run_id
        assert await self.scalar("SELECT status FROM health_routine_runs WHERE id = :id",
                                 id=run_id) == "running"
        assert await store.finish_run(self.engine, run_id, "ok", message_md="brief", now=now) is True
        assert await store.finish_run(self.engine, run_id, "ok", now=now) is False  # not running
        # A finished slot is never reclaimable: the unique row keeps its result. Backdate
        # started_at past the stale window so only the status — not the age — guards it.
        await self.execute("UPDATE health_routine_runs SET started_at = :at WHERE id = :id",
                           at=now - timedelta(minutes=16), id=run_id)
        assert await store.claim_slot(self.engine, row.id, "2026-12-20", now=now) is None
        assert await self.scalar("SELECT status FROM health_routine_runs WHERE id = :id",
                                 id=run_id) == "ok"
        with self.assertRaises(ValueError):
            await store.finish_run(self.engine, run_id, "running")

    async def test_record_routine_result_counts_consecutive_failures(self):
        row = await self.routine()
        assert await store.record_routine_result(self.engine, row.id, "failed", error="boom")
        assert await store.record_routine_result(self.engine, row.id, "failed", error="boom")
        failures = await self.scalar("SELECT failures FROM health_routines WHERE id = :id", id=row.id)
        last = await self.scalar("SELECT last_status FROM health_routines WHERE id = :id", id=row.id)
        assert (failures, last) == (2, "failed")
        await store.record_routine_result(self.engine, row.id, "skipped")
        assert await self.scalar("SELECT failures FROM health_routines WHERE id = :id",
                                 id=row.id) == 2  # a skip leaves the streak untouched
        await store.record_routine_result(self.engine, row.id, "ok")
        assert await self.scalar("SELECT failures FROM health_routines WHERE id = :id",
                                 id=row.id) == 0
        assert await self.scalar("SELECT last_ok_at IS NOT NULL FROM health_routines WHERE id = :id",
                                 id=row.id) is True
        assert await self.scalar("SELECT last_error FROM health_routines WHERE id = :id",
                                 id=row.id) is None

    async def test_activity_keyset_cursor_pages_without_overlap(self):
        row = await self.routine()
        base = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
        for index in range(5):
            run_id = await store.claim_slot(self.engine, row.id, f"slot-{index}")
            await self.execute("UPDATE health_routine_runs SET started_at = :at, status = 'ok' "
                               "WHERE id = :id", at=base + timedelta(minutes=index), id=run_id)
        first, cursor = await store.list_activity(self.engine, self.person, limit=2)
        assert [e.run.slot for e in first] == ["slot-4", "slot-3"] and cursor
        assert all(e.routine == "morning" for e in first)
        second, cursor2 = await store.list_activity(self.engine, self.person, cursor=cursor, limit=2)
        assert [e.run.slot for e in second] == ["slot-2", "slot-1"] and cursor2
        third, cursor3 = await store.list_activity(self.engine, self.person, cursor=cursor2, limit=2)
        assert [e.run.slot for e in third] == ["slot-0"] and cursor3 is None
        with self.assertRaises(store.BadCursor):
            await store.list_activity(self.engine, self.person, cursor="not-a-cursor")
        with self.assertRaises(ValueError):
            await store.list_activity(self.engine, self.person, limit=0)

    async def test_partner_reads_partner_facts_only_and_cannot_write(self):
        profile = await store.ensure_profile(self.engine, self.person)
        await store.ensure_profile(self.engine, self.other)
        linked = await store.update_profile(self.engine, self.person, models.ProfileUpdate(
            version=profile.version, partner_person_key=self.other))
        assert linked is not None and linked.partner_person_key == self.other
        private = await store.create_fact(self.engine, self.person, models.FactCreate(
            kind="allergy", title="Peanut"))
        shared = await store.create_fact(self.engine, self.person, models.FactCreate(
            kind="note", title="Shared", visibility="partner"))
        mine = await store.list_facts(self.engine, self.person)
        assert {f.id for f in mine} == {private.id, shared.id}
        seen = await store.list_facts(self.engine, self.person, viewer_key=self.other)
        assert [f.id for f in seen] == [shared.id]  # partner facts only
        with self.assertRaises(store.NotFound):
            await store.list_facts(self.engine, self.person, viewer_key="hb3-stranger")
        for write in (
            store.update_fact(self.engine, self.person, shared.id, models.FactUpdate(
                version=1, title="x"), viewer_key=self.other),
            store.delete_fact(self.engine, self.person, shared.id, viewer_key=self.other),
            store.confirm_fact(self.engine, self.person, shared.id, viewer_key=self.other),
        ):
            with self.assertRaises(store.PartnerReadOnly):
                await write
        with self.assertRaises(store.NotFound):
            await store.update_fact(self.engine, self.person, shared.id, models.FactUpdate(
                version=1, title="x"), viewer_key="hb3-stranger")

    async def test_fact_lifecycle_confirm_and_version(self):
        proposed = await store.create_fact(self.engine, self.person, models.FactCreate(
            kind="goal", title="Walk daily"), source="hale")
        assert proposed.confirmed_at is None and proposed.source == "hale"
        own = await store.create_fact(self.engine, self.person, models.FactCreate(
            kind="note", title="Mine"))
        assert own.confirmed_at is not None  # user rows are confirmed on insert (03 §3.2)
        confirmed = await store.confirm_fact(self.engine, self.person, proposed.id)
        assert confirmed is not None and confirmed.confirmed_at is not None
        updated = await store.update_fact(self.engine, self.person, own.id, models.FactUpdate(
            version=1, detail="detail"))
        assert updated is not None and updated.version == 2
        with self.assertRaises(store.VersionConflict):
            await store.update_fact(self.engine, self.person, own.id, models.FactUpdate(
                version=1, detail="stale"))
        assert await store.update_fact(self.engine, self.person, 999999, models.FactUpdate(
            version=1, title="x")) is None  # absent row → None, not VersionConflict
        assert await store.delete_fact(self.engine, self.person, own.id) is True
        assert [f.id for f in await store.list_facts(self.engine, self.person)] == [proposed.id]

    async def test_goals_crud_version_and_owner_only(self):
        goal = await store.create_goal(self.engine, self.person, models.GoalCreate(
            metric="weight_kg", title="Weigh less", start_on="2026-01-01", target_on="2026-06-01"))
        assert goal.status == "active" and goal.version == 1
        assert [g.id for g in await store.list_goals(self.engine, self.person)] == [goal.id]
        with self.assertRaises(store.NotFound):
            await store.list_goals(self.engine, self.person, viewer_key=self.other)
        updated = await store.update_goal(self.engine, self.person, goal.id, models.GoalUpdate(
            version=1, status="met"))
        assert updated is not None and updated.status == "met" and updated.version == 2
        with self.assertRaises(store.VersionConflict):
            await store.update_goal(self.engine, self.person, goal.id, models.GoalUpdate(
                version=1, status="dropped"))
        assert await store.delete_goal(self.engine, self.person, goal.id) is True
        assert await store.list_goals(self.engine, self.person) == []

    async def test_principles_crud_rev_lock_and_active_set(self):
        await store.ensure_profile(self.engine, self.person)
        pack = await store.create_principle(self.engine, self.person, models.PrincipleCreate(
            title="My pack", category="diet", summary="s",
            rules=[models.PrincipleRule(id="r1", text="Eat veg", kind="do", weight=2)]))
        assert pack.kind == "custom" and pack.owner_person == self.person
        library, active = await store.list_principles(self.engine, self.person)
        assert {p.id for p in library} >= {"mediterranean", pack.id}
        assert [a.principle_id for a in active] == ["mediterranean"]
        copy = await store.duplicate_principle(self.engine, self.person, pack.id)
        assert copy is not None and copy.id != pack.id and copy.kind == "custom"
        assert copy.owner_person == self.person and copy.title.startswith("Copy of")
        assert len(copy.rules) == 1  # the rules are copied
        builtin_copy = await store.duplicate_principle(self.engine, self.person, "mediterranean")
        assert builtin_copy is not None and builtin_copy.kind == "custom"
        assert await store.duplicate_principle(self.engine, self.person, "no-such-pack") is None
        updated = await store.update_principle(self.engine, self.person, pack.id,
                                               models.PrincipleUpdate(rev=1, title="Renamed"))
        assert updated is not None and updated.rev == 2 and updated.title == "Renamed"
        with self.assertRaises(store.VersionConflict):
            await store.update_principle(self.engine, self.person, pack.id,
                                         models.PrincipleUpdate(rev=1, title="stale"))
        with self.assertRaises(store.BuiltinPrinciple):
            await store.update_principle(self.engine, self.person, "mediterranean",
                                         models.PrincipleUpdate(rev=1, title="x"))
        new_active = await store.set_active_principles(self.engine, self.person, [
            models.ActivePrincipleInput(principle_id=pack.id, position=0, strictness="guide")])
        assert [(a.principle_id, a.strictness) for a in new_active] == [(pack.id, "guide")]
        with self.assertRaises(ValueError):
            await store.set_active_principles(self.engine, self.person, [
                models.ActivePrincipleInput(principle_id=pack.id, position=i) for i in range(7)])
        with self.assertRaises(store.NotFound):
            await store.set_active_principles(self.engine, self.person, [
                models.ActivePrincipleInput(principle_id="no-such-pack")])
        assert await store.delete_principle(self.engine, self.person, pack.id) is True
        library, active = await store.list_principles(self.engine, self.person)
        assert pack.id not in {p.id for p in library} and active == []  # dropped from active sets
        with self.assertRaises(store.BuiltinPrinciple):
            await store.delete_principle(self.engine, self.person, "mediterranean")

    async def test_principle_ids_conform_to_the_slug_check_for_any_title(self):
        # Migration 0073 constrains health_principles.id with CHECK (id ~
        # '^[a-z][a-z0-9-]{1,47}$') while PrincipleCreate.title allows any 1-80 chars
        # (HB-02), so the store must emit a conforming id for every title — a raw
        # IntegrityError here would surface as a 500 on POST /principles and
        # POST /principles/{id}/duplicate (06 §6.2).
        slug = re.compile(r"^[a-z][a-z0-9-]{1,47}$")
        await store.ensure_profile(self.engine, self.person)
        packs = []
        for title in ("Grøntsager og fuldkorn", "Æble", "5 om dagen", "ÆØÅ"):
            pack = await store.create_principle(
                self.engine, self.person, models.PrincipleCreate(title=title, category="diet"))
            assert slug.match(pack.id), (title, pack.id)
            packs.append(pack)
        assert len({p.id for p in packs}) == len(packs)  # the unique suffix keeps ids distinct
        # A title no character of which folds to ASCII falls back to 'pack' (a leading letter).
        fallback = await store.create_principle(
            self.engine, self.person, models.PrincipleCreate(title="日本語", category="diet"))
        assert fallback.id.startswith("pack-") and slug.match(fallback.id), fallback.id
        copy = await store.duplicate_principle(self.engine, self.person, packs[0].id)
        assert copy is not None and slug.match(copy.id), copy
        assert copy.id != packs[0].id  # a duplicate of a Danish-titled pack

    async def test_documents_chunks_status_and_purge(self):
        profile = await store.ensure_profile(self.engine, self.person)
        await store.ensure_profile(self.engine, self.other)
        await store.update_profile(self.engine, self.person, models.ProfileUpdate(
            version=profile.version, partner_person_key=self.other))
        doc = await store.create_document(self.engine, self.person, title="Guide",
                                          mime="text/plain", text_content="body")
        shared = await store.create_document(self.engine, self.person, title="Shared",
                                             mime="text/markdown", visibility="partner")
        household = await store.create_document(self.engine, None, title="Corpus",
                                                mime="text/plain", visibility="household")
        assert {d.id for d in await store.list_documents(self.engine, self.person)} == {doc.id, shared.id}
        assert [d.id for d in await store.list_documents(
            self.engine, self.person, viewer_key=self.other)] == [shared.id]
        assert [d.id for d in await store.list_documents(self.engine, None)] == [household.id]
        assert doc.id in [d.id for d in await store.pending_documents(self.engine)]
        assert await store.replace_chunks(self.engine, doc.id, ["first", "second"]) == 2
        assert [c.text for c in await store.list_chunks(self.engine, doc.id)] == ["first", "second"]
        assert await store.set_document_status(self.engine, doc.id, "indexed", chunk_count=2)
        with self.assertRaises(store.PartnerReadOnly):
            await store.delete_document(self.engine, self.person, shared.id, viewer_key=self.other)
        assert await store.delete_document(self.engine, self.person, doc.id) is True
        assert [d.id for d in await store.list_documents(self.engine, self.person)] == [shared.id]
        # Purge: runs older than 180 days go, recent ones stay (07 §7.6); the boundary is
        # strict — a run exactly 180 days old is still kept.
        row = await self.routine()
        now = datetime(2026, 12, 20, tzinfo=UTC)
        ids = {}
        for name, age in (("old", 181), ("edge", 180), ("new", 10)):
            ids[name] = await store.claim_slot(self.engine, row.id, name, now=now)
            await self.execute("UPDATE health_routine_runs SET started_at = :at WHERE id = :id",
                               at=now - timedelta(days=age), id=ids[name])
        assert await store.purge_runs(self.engine, now=now) >= 1
        remaining = await self.scalar(
            "SELECT count(*) FROM health_routine_runs WHERE id = ANY(CAST(:ids AS bigint[]))",
            ids=list(ids.values()))
        assert remaining == 2  # the 181-day run is gone; the 180-day and 10-day runs are kept


if __name__ == "__main__":
    unittest.main()
