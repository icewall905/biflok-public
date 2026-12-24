"""A person's own instructions are stored, listed, edited and removed on their own route."""

import asyncio
import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth
from biflok.api import create_app
from biflok.db import database_url
from biflok.rules import NewRule, RuleChange, RuleStore

PEOPLE = "/admin/api/people"
ME = "/admin/api/me"
requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)


class Registry:
    """The registry over the disposable database, with two adults and a linked viewer."""

    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.app = create_app()
        self.app.state.db = self.engine
        self.own = f"rules-own-{uuid4().hex[:8]}"
        self.other = f"rules-other-{uuid4().hex[:8]}"
        self.username = f"rules-account-{uuid4().hex[:8]}"

    async def __aenter__(self):
        async with self.engine.begin() as connection:
            for key in (self.own, self.other):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Rules fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": self.own, "username": self.username})
        return self

    async def __aexit__(self, *_):
        async with self.engine.begin() as connection:
            # person_rules goes with the person through ON DELETE CASCADE.
            await connection.execute(text("DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                                     {"keys": [self.own, self.other]})
        await self.engine.dispose()

    def client(self, username=None, role="viewer"):
        """Sign in as one account: the linked viewer by default, or an administrator."""
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": self.username if username is None else username, "role": role,
        }
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                 base_url="http://console.test")

    async def rows(self, key):
        async with self.engine.connect() as connection:
            rows = (await connection.execute(text("""
                SELECT id, person_key, kind, text, source, confidence, status, source_turn_id
                FROM person_rules WHERE person_key = :key ORDER BY id
            """), {"key": key})).mappings()
            return [dict(row) for row in rows]


@requires_database
def test_a_person_adds_lists_edits_and_removes_their_own_rules():
    async def exercise():
        async with Registry() as registry:
            async with registry.client() as api:
                path = f"{ME}/rules"
                assert (await api.get(path)).json() == []
                created = await api.post(path, json={"kind": "like", "text": "likes jazz"})
                assert created.status_code == 201, created.text
                rule = created.json()
                assert (rule["kind"], rule["text"], rule["source"], rule["status"]) == (
                    "like", "jazz", "explicit", "active")
                assert (rule["confidence"], rule["source_turn_id"]) == (1, None)
                assert rule["person_key"] == registry.own

                # Newest first, and each filter narrows the list on its own.
                await api.post(path, json={"kind": "style", "text": "Answer briefly"})
                await api.post(path, json={"kind": "dislike", "text": "dislikes anise"})
                listed = (await api.get(path)).json()
                assert [row["text"] for row in listed] == [
                    "anise", "Answer briefly", "jazz"]
                assert [row["text"] for row in (await api.get(path, params={"kind": "style"})).json()] == [
                    "Answer briefly"]
                assert (await api.get(path, params={"status": "pending"})).json() == []
                assert len((await api.get(path, params={"status": "active"})).json()) == 3

                edited = await api.put(f"{path}/{rule['id']}", json={
                    "text": "Loves jazz", "kind": "like", "confidence": 0.5,
                })
                assert edited.status_code == 200, edited.text
                assert (edited.json()["text"], edited.json()["confidence"]) == ("Loves jazz", 0.5)
                rejected = await api.put(f"{path}/{rule['id']}", json={"status": "rejected"})
                assert rejected.json()["status"] == "rejected"
                assert (await api.get(path, params={"kind": "like"})).json()[0]["status"] == "rejected"
                assert (await api.put(f"{path}/{rule['id']}", json={"status": "active"})).json()[
                    "status"] == "active"
                assert (await api.put(f"{path}/{rule['id']}", json={})).status_code == 422
                assert (await api.put(f"{path}/{rule['id']}", json={"kind": "sulk"})).status_code == 422

                assert (await api.delete(f"{path}/{rule['id']}")).status_code == 204
                assert (await api.delete(f"{path}/{rule['id']}")).status_code == 404
                assert [row["text"] for row in await registry.rows(registry.own)] == [
                    "Answer briefly", "anise"]

                # A rule is one line, so an essay is refused rather than truncated.
                too_long = await api.post(path, json={"kind": "style", "text": "x" * 501})
                assert too_long.status_code == 422
                assert (await api.post(path, json={"kind": "style", "text": "  "})).status_code == 422
    asyncio.run(exercise())


@requires_database
def test_the_administrator_route_reaches_one_persons_rules():
    async def exercise():
        async with Registry() as registry:
            async with registry.client(role="admin") as api:
                path = f"{PEOPLE}/{registry.other}/rules"
                created = await api.post(path, json={"kind": "dont", "text": "Never call me at six"})
                assert created.status_code == 201, created.text
                rule_id = created.json()["id"]
                assert created.json()["person_key"] == registry.other
                listed = await api.get(path)
                assert [row["id"] for row in listed.json()] == [rule_id]
                assert (await api.get(f"{PEOPLE}/{registry.own}/rules")).json() == []
                assert (await api.put(f"{path}/{rule_id}", json={"text": "Never call me early"})).json()[
                    "text"] == "Never call me early"
                assert (await api.delete(f"{path}/{rule_id}")).status_code == 204
                assert (await api.get(path)).json() == []
                assert (await api.post(f"{PEOPLE}/nobody-at-all/rules", json={
                    "kind": "like", "text": "likes jazz"})).status_code == 404
    asyncio.run(exercise())


@requires_database
def test_a_viewer_only_reaches_their_own_rules():
    async def exercise():
        async with Registry() as registry:
            theirs = await RuleStore(registry.engine).create(NewRule(
                person_key=registry.other, kind="fact_about_me", text="Has a cat"))
            async with registry.client() as api:
                for method, path in (
                    ("get", f"{PEOPLE}/{registry.other}/rules"),
                    ("post", f"{PEOPLE}/{registry.other}/rules"),
                    ("put", f"{PEOPLE}/{registry.other}/rules/{theirs.id}"),
                    ("delete", f"{PEOPLE}/{registry.other}/rules/{theirs.id}"),
                ):
                    refused = await api.request(
                        method.upper(), path, json={"kind": "like", "text": "likes jazz"})
                    assert refused.status_code in (403, 422), (method, refused.text)
                    assert "Has a cat" not in refused.text
                assert (await api.get(f"{ME}/rules")).json() == []
                assert (await api.get(f"{ME}/rules", params={"person": registry.other})).status_code == 403
                assert (await api.put(f"{ME}/rules/{theirs.id}", json={"text": "Mine now"})).status_code == 404
                assert (await api.delete(f"{ME}/rules/{theirs.id}")).status_code == 404
            assert [row["text"] for row in await registry.rows(registry.other)] == ["Has a cat"]
    asyncio.run(exercise())


@requires_database
def test_an_administrator_manages_another_person_through_me():
    async def exercise():
        async with Registry() as registry:
            async with registry.client(username="rules-admin", role="admin") as api:
                path = f"{ME}/rules"
                created = await api.post(path, params={"person": registry.own}, json={
                    "kind": "style", "text": "Answer in Danish"})
                assert created.status_code == 201, created.text
                rule_id = created.json()["id"]
                listed = await api.get(path, params={"person": registry.own})
                assert [row["text"] for row in listed.json()] == ["Answer in Danish"]
                assert (await api.get(path, params={"person": registry.other})).json() == []
                assert (await api.get(path, params={"person": "nobody-at-all"})).status_code == 404
                assert (await api.put(f"{path}/{rule_id}", params={"person": registry.own},
                                      json={"status": "rejected"})).json()["status"] == "rejected"
                assert (await api.delete(f"{path}/{rule_id}", params={"person": registry.own})).status_code == 204
                assert (await api.get(path, params={"person": registry.own})).json() == []
    asyncio.run(exercise())


@requires_database
def test_the_store_keeps_owner_scoped_reads_and_status_transitions():
    async def exercise():
        async with Registry() as registry:
            store = RuleStore(registry.engine)
            pending = await store.create(NewRule(
                person_key=registry.own, kind="style", text="Answer in Danish", source="learned",
                confidence=0.7, status="pending"))
            assert await store.get(pending.id) == pending
            assert await store.get(pending.id, person_key=registry.other) is None
            assert await store.list(registry.other) == []
            assert await store.approve(pending.id, person_key=registry.other) is None
            approved = await store.approve(pending.id, person_key=registry.own)
            assert (approved.status, approved.source, approved.confidence) == ("active", "learned", 0.7)
            assert (await store.reject(pending.id, person_key=registry.own)).status == "rejected"
            kinds = await store.create(NewRule(person_key=registry.own, kind="do", text="Water plants"))
            assert [rule.id for rule in await store.list(registry.own, kinds=["do"])] == [kinds.id]
            assert [rule.id for rule in await store.list(registry.own, statuses=["active"])] == [kinds.id]
            assert (await store.update(pending.id, RuleChange(text="Answer briefly"),
                                       person_key=registry.own)).text == "Answer briefly"
            assert await store.delete(pending.id, person_key=registry.other) is False
            assert await store.delete(pending.id, person_key=registry.own) is True
            assert [rule.id for rule in await store.list(registry.own)] == [kinds.id]
    asyncio.run(exercise())


@requires_database
def test_a_rules_lifetime_ends_with_its_person_and_its_turn():
    async def exercise():
        async with Registry() as registry:
            store = RuleStore(registry.engine)
            async with registry.engine.begin() as connection:
                turn = await connection.scalar(text("""
                    INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans)
                    VALUES (:turn, 'console', 'ok', 1, (SELECT min(id) FROM config_revisions), '[]'::jsonb)
                    RETURNING id
                """), {"turn": uuid4()})
            from_turn = await store.create(NewRule(
                person_key=registry.own, kind="do", text="Call the dentist",
                source="learned", confidence=0.9, status="pending", source_turn_id=turn))
            assert from_turn.source_turn_id == turn
            async with registry.engine.begin() as connection:
                await connection.execute(text("DELETE FROM turns WHERE id = :turn"), {"turn": turn})
            kept = await store.get(from_turn.id)
            assert (kept.text, kept.source_turn_id) == ("Call the dentist", None)

            async with registry.engine.begin() as connection:
                await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": registry.own})
            assert await store.get(from_turn.id) is None
            async with registry.engine.connect() as connection:
                left = await connection.scalar(text(
                    "SELECT count(*) FROM person_rules WHERE person_key = :key"), {"key": registry.own})
            assert left == 0
    asyncio.run(exercise())


@requires_database
def test_a_rule_whose_time_has_passed_leaves_the_prompt_and_then_the_list():
    from datetime import datetime, timedelta, timezone

    from biflok.rules import bounded

    async def exercise():
        async with Registry() as registry:
            store = RuleStore(registry.engine)
            past = datetime.now(timezone.utc) - timedelta(minutes=1)
            ended = await store.create(NewRule(person_key=registry.own, kind="fact_about_me",
                                               text="On leave", valid_until=past))
            lasting = await store.create(NewRule(person_key=registry.own, kind="like", text="tea"))
            worded = await store.create(bounded(NewRule(
                person_key=registry.own, kind="fact_about_me",
                text="No bakery shifts during the Christmas vacation, which runs until January",
            ), "Europe/Copenhagen"))
            assert worded.valid_until is not None and worded.valid_until > datetime.now(timezone.utc)
            current = {rule.id for rule in await store.list(registry.own, statuses=("active",), current=True)}
            assert current == {lasting.id, worded.id}
            assert await store.retire_expired() >= 1
            assert (await store.get(ended.id)).status == "rejected"
            cleared = await store.update(worded.id, RuleChange.model_validate({"valid_until": None}))
            assert cleared.valid_until is None

    asyncio.run(exercise())
