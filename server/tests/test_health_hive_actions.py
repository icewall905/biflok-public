"""HB-24: hive.health.* actions (06 §6.4), MCP read-token filtering and Hale's grants."""
from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import db, pipeline
from biflok.health import models, principles, routines, store
from biflok.hive import actions, bee_console, seeds
from biflok.hive.context import CallContext
from biflok.mcp_server import McpToken, _tool_definitions
from biflok.settings_store import SecretBox
from fixtures.fake_healthhub import FakeHealthHub
from test_health_registry import adult_turn, wiring_state

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
HEALTH_READ = {
    "hive.health.overview", "hive.health.routines.list", "hive.health.facts.list",
    "hive.health.knowledge.search", "hive.health.day", "hive.health.trend",
    "hive.health.board",
}
HEALTH_WRITE = {
    "hive.health.routine.run", "hive.health.routine.set", "hive.health.fact.add",
    "hive.health.plan_week",
}
HEALTH_ALL = HEALTH_READ | HEALTH_WRITE
TOKEN = "healthhub-fixture-token"


def test_turn_registry_builds_without_duplicate_ids_and_hale_has_no_hive_health_write():
    registry = pipeline.turn_registry(wiring_state(), adult_turn())
    ids = list(registry.tools)
    assert len(ids) == len(set(ids))
    assert HEALTH_ALL <= set(ids)
    grants = next(pack for pack in seeds.TOOL_PACK_SEEDS if pack["id"] == "health")["grants"]
    granted, _ = bee_console.allowed_ids(grants, "health", registry.tools)
    assert not ({tool_id for tool_id in granted if tool_id.startswith("hive.")}
                & {name for name, action in actions.ACTIONS.items() if action.access == "write"})
    assert not any(tool_id.startswith("hive.health.") for tool_id in granted)


def test_mcp_read_token_sees_read_health_actions_only():
    for token in (
        McpToken(None, "deployment", "full", None, False),
        McpToken(7, "limited-read", "limited", "alice", False),
    ):
        names = {tool["name"] for tool in _tool_definitions(token)}
        assert HEALTH_READ <= names
        assert not (HEALTH_WRITE & names)
    writer = McpToken(8, "writer", "full", None, True)
    assert HEALTH_ALL <= {tool["name"] for tool in _tool_definitions(writer)}


@requires_database
class HealthHiveActionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.box = SecretBox(Fernet.generate_key().decode())
        self.person = f"hb24-act-{uuid4().hex[:8]}"
        self.other = f"hb24-act-{uuid4().hex[:8]}"
        self.fake = FakeHealthHub()
        self.created_docs: list[int] = []
        import httpx
        self.state = SimpleNamespace(
            db=self.engine, secret_box=self.box,
            health_transport=httpx.MockTransport(self.fake.handler))
        async with self.engine.connect() as connection:
            self.had_stub = await connection.scalar(text(
                "SELECT count(*) FROM health_principles WHERE id = 'mediterranean'")) or 0
            self.had_builtins = [r[0] for r in await connection.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(principles.BUILTIN_IDS)})]
        async with self.engine.begin() as connection:
            for key in (self.person, self.other):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:k, 'Action fixture', 'adult', 'UTC')"), {"k": key})
            await connection.execute(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'Fixture', CAST(:cfg AS jsonb), :secret)"),
                {"p": self.person, "cfg": json.dumps({"url": "https://health.example"}),
                 "secret": self.box.encrypt(TOKEN)})
        for key in (self.person, self.other):
            await store.ensure_profile(self.engine, key)
        routines.HANDLERS.pop("track_guard", None)
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        routines.HANDLERS.pop("track_guard", None)
        async with self.engine.begin() as connection:
            if self.created_docs:
                await connection.execute(text(
                    "DELETE FROM health_documents WHERE id = ANY(CAST(:ids AS bigint[]))"),
                    {"ids": self.created_docs})
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:k AS text[]))"),
                {"k": [self.person, self.other]})
            if not self.had_stub:
                await connection.execute(text(
                    "DELETE FROM health_principles WHERE id = 'mediterranean'"))
            await connection.execute(text(
                "DELETE FROM health_principles WHERE kind = 'builtin' "
                "AND id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(principles.BUILTIN_IDS), "kept": self.had_builtins})

    def context(self, person=None, *, author_kind="token", admin=False):
        ctx = CallContext.for_person(
            person or self.person, is_admin=admin, via="mcp", engine=self.engine,
            author_kind=author_kind, token_name="hb24" if author_kind == "token" else None)
        ctx.extra = {"state": self.state}
        return ctx

    async def call(self, name, arguments=None, **kwargs):
        return await actions.call(name, arguments or {}, self.context(**kwargs))

    async def test_overview_routines_facts_and_person_scoping(self):
        overview = await self.call("hive.health.overview", author_kind="person")
        assert overview["person"] == self.person and overview["profile"] and overview["enabled"]
        assert overview["connections"] == {"healthhub": True, "lifehub_mcp": False}
        listed = await self.call("hive.health.routines.list", author_kind="person")
        assert len(listed["routines"]) == len(models.ROUTINE_DEFAULTS)
        with pytest.raises(actions.ActionError) as error:
            await self.call("hive.health.overview", {"person": self.person},
                            person=self.other, author_kind="person")
        assert error.value.code == "forbidden"

    async def test_fact_add_validates_writes_reason_and_lists_confirmed(self):
        with pytest.raises(ValidationError):
            await self.call("hive.health.fact.add", {"kind": "allergy", "title": "Peanuts"})
        added = await self.call("hive.health.fact.add", {
            "kind": "allergy", "title": "Peanuts", "severity": "high",
            "detail": "Carry an antihistamine", "observed_on": "2026-01-02",
            "valid_until": "2027-01-02", "reason": "Owner reported it",
        })
        assert added["person_key"] == self.person and added["source"] == "user"
        listed = await self.call("hive.health.facts.list", author_kind="person")
        assert [fact["title"] for fact in listed["facts"]] == ["Peanuts"]
        for bad in (
            {"kind": "allergy", "title": "API key", "detail": "sk-abcdef0123456789abcdef",
             "reason": "x"},
            {"kind": "allergy", "title": "Bad date", "observed_on": "2026-02-30", "reason": "x"},
            {"kind": "not-a-kind", "title": "Bad kind", "reason": "x"},
        ):
            with pytest.raises(actions.ActionError) as error:
                await self.call("hive.health.fact.add", bad)
            assert error.value.code == "invalid", bad

    async def index_doc(self, person, title, visibility, chunks, *, indexed=True):
        document = await store.create_document(
            self.engine, person, title=title, mime="text/markdown",
            visibility=visibility, text_content=" ".join(chunks))
        self.created_docs.append(document.id)
        await store.replace_chunks(self.engine, document.id, chunks)
        if indexed:
            await store.set_document_status(self.engine, document.id, "indexed",
                                            chunk_count=len(chunks))
        return document

    async def link_partner(self, person, partner):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE health_profiles SET partner_person_key = :partner "
                "WHERE person_key = :person"), {"person": person, "partner": partner})

    async def test_knowledge_search_is_scoped_to_visible_documents(self):
        own = await store.create_document(
            self.engine, self.person, title="Own notes", mime="text/markdown",
            text_content="Blueberry breakfast notes for the user.")
        self.created_docs.append(own.id)
        await store.replace_chunks(self.engine, own.id,
                                   ["Blueberry with yoghurt works well."])
        await store.set_document_status(self.engine, own.id, "indexed", chunk_count=1)
        other = await store.create_document(
            self.engine, self.other, title="Other private", mime="text/markdown",
            text_content="Blueberry secret of the other person.")
        self.created_docs.append(other.id)
        await store.replace_chunks(self.engine, other.id, ["Blueberry secret text."])
        await store.set_document_status(self.engine, other.id, "indexed", chunk_count=1)
        household = await store.create_document(
            self.engine, None, title="Household", mime="text/markdown",
            visibility="household", text_content="Household blueberry guide.")
        self.created_docs.append(household.id)
        await store.replace_chunks(self.engine, household.id, ["Blueberry household tip."])
        await store.set_document_status(self.engine, household.id, "indexed", chunk_count=1)
        found = await self.call("hive.health.knowledge.search",
                                {"query": "blueberry", "limit": 10}, author_kind="person")
        titles = {row["title"] for row in found["results"]}
        assert titles == {"Own notes", "Household"}
        assert "Other private" not in titles
        assert all(len(row["snippet"]) <= 600 for row in found["results"])

    async def seed_search_docs(self):
        await self.index_doc(self.other, "B shared", "partner",
                             ["blueberry shared by B"])
        await self.index_doc(self.other, "B private", "private",
                             ["blueberry private of B"])
        await self.index_doc(self.other, "B pending", "partner",
                             ["blueberry pending by B"], indexed=False)
        deleted = await self.index_doc(self.other, "B deleted", "partner",
                                       ["blueberry deleted by B"])
        await store.delete_document(self.engine, self.other, deleted.id)
        await self.index_doc(self.person, "Own private", "private", ["blueberry own"])
        await self.index_doc(None, "Household", "household", ["blueberry household"])

    async def search_titles(self, viewer):
        found = await self.call("hive.health.knowledge.search",
                                {"query": "blueberry", "limit": 10}, person=viewer)
        assert all(len(row["snippet"]) <= 600 for row in found["results"])
        return {row["title"] for row in found["results"]}

    async def test_knowledge_search_hides_partner_doc_when_only_viewer_links(self):
        await self.seed_search_docs()
        # A links to B, but B does not link to A: A must not see B's partner document.
        await self.link_partner(self.person, self.other)
        assert await self.search_titles(self.person) == {"Own private", "Household"}
        assert await self.search_titles(self.other) == {
            "B shared", "B private", "Household"}

    async def test_knowledge_search_shows_partner_doc_when_owner_links_viewer(self):
        await self.seed_search_docs()
        # B links to A, but A does not link to B: A sees B's partner document.
        await self.link_partner(self.other, self.person)
        assert await self.search_titles(self.person) == {
            "B shared", "Own private", "Household"}
        assert await self.search_titles(self.other) == {
            "B shared", "B private", "Household"}

    async def test_fact_add_source_comes_from_call_context(self):
        proposed = await self.call("hive.health.fact.add", {
            "kind": "note", "title": "Hale suggestion", "reason": "From chat"},
            author_kind="bee")
        assert proposed["source"] == "hale" and proposed["confirmed_at"] is None
        direct = await self.call("hive.health.fact.add", {
            "kind": "note", "title": "Owner fact", "reason": "Owner reported"},
            author_kind="person")
        assert direct["source"] == "user" and direct["confirmed_at"] is not None

    async def test_routine_set_and_run_default_dry_run(self):
        with pytest.raises(ValidationError):
            await self.call("hive.health.routine.set", {"routine": "morning", "enabled": False})
        row = next(r for r in await store.list_routines(self.engine, self.person)
                   if r.routine == "morning")
        changed = await self.call("hive.health.routine.set", {
            "routine": "morning", "enabled": False, "at_time": "08:15", "version": row.version,
            "delivery": "inbox", "reason": "Owner asked"})
        assert changed["enabled"] is False and changed["at_time"] == "08:15:00"
        with pytest.raises(actions.ActionError) as error:
            await self.call("hive.health.routine.set", {
                "routine": "morning", "enabled": True, "version": row.version, "reason": "Stale"})
        assert error.value.code == "conflict"
        with pytest.raises(actions.ActionError) as error:
            await self.call("hive.health.routine.set", {
                "routine": "nope", "enabled": True, "reason": "Unknown"})
        assert error.value.code == "not_found"

        async def stub(ctx):
            return routines.RoutineResult("ok", text=f"stub {ctx.slot}")

        routines.register_handler("track_guard", stub)
        preview = await self.call("hive.health.routine.run", {
            "routine": "track_guard", "reason": "Preview"})
        assert preview["run_id"] is None and preview["status"] == "ok"
        assert preview["message_md"].startswith("stub ")
        ran = await self.call("hive.health.routine.run", {
            "routine": "track_guard", "dry_run": False, "reason": "Run now"})
        assert ran["status"] == "ok" and ran["run_id"] is not None
        with pytest.raises(actions.ActionError) as error:
            await self.call("hive.health.routine.run", {
                "routine": "unregistered", "reason": "No handler"})
        assert error.value.code == "unavailable"

    async def test_healthhub_reads_and_plan_week_use_the_fake(self):
        day = await self.call("hive.health.day", {"day": "2026-02-02"}, author_kind="person")
        assert day
        trend = await self.call("hive.health.trend", {"days": 14}, author_kind="person")
        assert trend
        board = await self.call("hive.health.board",
                                {"date_from": "2026-02-02", "days": 7}, author_kind="person")
        assert board
        paths = [call["path"] for call in self.fake.calls]
        assert "/days/2026-02-02/log" in paths
        assert "/weight/trend" in paths and "/board" in paths
        with pytest.raises(actions.ActionError) as error:
            await self.call("hive.health.day", {"date": "2026-bad"}, author_kind="person")
        assert error.value.code == "invalid"
        with pytest.raises(ValidationError):
            await self.call("hive.health.plan_week", {
                "slots": [{"date": "2026-02-02", "meal": "dinner"}]})
        planned = await self.call("hive.health.plan_week", {
            "slots": [{"date": "2026-02-02", "meal": "dinner"}], "reason": "Plan the week"})
        assert planned
        assert self.fake.calls[-1]["path"] == "/plan/week"
        assert all(TOKEN not in json.dumps(call) for call in self.fake.calls)
