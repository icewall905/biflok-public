"""Registry erasure has explicit confirmation and retains a content-free audit."""

import asyncio
from hashlib import sha256
import os
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth
from biflok import people_api
from biflok.api import create_app
from biflok.db import database_url
from biflok.identity import console_account
from biflok.watches import NewWatch, WatchStore


def test_a_matrix_channel_names_a_room_or_a_person():
    """A room is posted into; a Matrix ID is where the bot writes a direct message."""
    for target in ("!home:matrix.example", "@ice:matrix.example"):
        assert people_api.Channel(kind="matrix", target=target, priority=1).target == target
    for target in ("home:matrix.example", "matrix", "@ice"):
        with pytest.raises(ValueError):
            people_api.Channel(kind="matrix", target=target, priority=1)


async def conversation_to_export(connection, person):
    """One turn, one episode and one open loop for the person, the way the memory worker keeps them."""
    thread = f"p:{person}:mycroft"
    turn_id = await connection.scalar(text("""
        INSERT INTO conversation_turns (assistant_id, person_key, trust, thread_key, channel, source,
            user_text, reply_text)
        VALUES ('mycroft', :key, 'verified', :thread, 'console', 'console',
            'Synthetic question', 'Synthetic reply')
        RETURNING id
    """), {"key": person, "thread": thread})
    episode_id = await connection.scalar(text("""
        INSERT INTO episodes (assistant_id, person_key, thread_key, started_at, ended_at, turn_count,
            channels, title, summary, status)
        VALUES ('mycroft', :key, :thread, now() - interval '10 minutes', now(),
            1, ARRAY['console']::text[], 'Synthetic episode', 'Synthetic summary', 'ready')
        RETURNING id
    """), {"key": person, "thread": thread})
    await connection.execute(text(
        "UPDATE conversation_turns SET episode_id = :episode WHERE id = :turn"),
        {"episode": episode_id, "turn": turn_id})
    loop_id = await connection.scalar(text("""
        INSERT INTO open_loops (person_key, assistant_id, episode_id, text, due_after)
        VALUES (:key, 'mycroft', :episode, 'Synthetic dentist appointment', now())
        RETURNING id
    """), {"key": person, "episode": episode_id})
    return turn_id, episode_id, loop_id


async def forget_conversations(connection, people):
    params = {"keys": list(people)}
    await connection.execute(text(
        "DELETE FROM open_loops WHERE person_key = ANY(CAST(:keys AS text[]))"), params)
    await connection.execute(text(
        "DELETE FROM conversation_turns WHERE person_key = ANY(CAST(:keys AS text[]))"), params)
    await connection.execute(text(
        "DELETE FROM episodes WHERE person_key = ANY(CAST(:keys AS text[]))"), params)


@pytest.mark.skipif(os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires disposable PostgreSQL")
def test_linked_account_and_confirmed_erasure():
    async def exercise():
        engine = create_async_engine(database_url())
        person = f"alex-{uuid4().hex[:12]}"
        params = {"key": person, "digest": sha256(person.encode()).hexdigest()}
        app = create_app()
        app.state.db = engine
        app.dependency_overrides[auth.require_admin] = lambda: {"username": "test-admin", "role": "admin"}
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                created = await client.post("/admin/api/people", json={"key": person, "display_name": "Alex"})
                assert created.status_code == 201
                path = f"/admin/api/people/{person}"
                linked = await client.put(path + "/identities", json={
                    "updated_at": created.json()["updated_at"],
                    "identities": [{"kind": "console_user", "value": "test-account"}],
                })
                assert linked.status_code == 200
                actor = await console_account(SimpleNamespace(db=engine), "test-account")
                assert (actor.person_key, actor.trust) == (person, "verified")
                async with engine.begin() as connection:
                    await connection.execute(text("""
                        INSERT INTO memories (person, category, content) VALUES (:key, 'fact', 'Synthetic fact')
                    """), params)
                    turn_id, episode_id, loop_id = await conversation_to_export(connection, person)
                exported = await client.get(path + "/export")
                assert exported.status_code == 200
                sections = exported.json()
                assert [row["id"] for row in sections["conversation_turns"]] == [turn_id]
                assert sections["conversation_turns"][0]["reply_text"] == "Synthetic reply"
                assert [row["id"] for row in sections["episodes"]] == [episode_id]
                assert [row["id"] for row in sections["open_loops"]] == [loop_id]
                denied = await client.request("DELETE", path, json={
                    "confirm": "sam", "updated_at": linked.json()["updated_at"],
                })
                assert denied.status_code == 422
                erased = await client.request("DELETE", path, json={
                    "confirm": person, "updated_at": linked.json()["updated_at"],
                })
                assert erased.status_code == 200
                assert (await client.get(path)).status_code == 404
                assert await console_account(SimpleNamespace(db=engine), "test-account") is None
            async with engine.connect() as connection:
                assert not await connection.scalar(text("SELECT 1 FROM memories WHERE person = :key"), params)
                for table in ("conversation_turns", "episodes", "open_loops"):
                    assert not await connection.scalar(
                        text(f"SELECT 1 FROM {table} WHERE person_key = :key"), params), table
                assert await connection.scalar(text("""
                    SELECT 1 FROM settings_revisions WHERE section = 'person_erasure' AND snapshot->>'key_hash' = :digest
                """), params)
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM memories WHERE person = :key"), params)
                await forget_conversations(connection, [person])
                await connection.execute(text("DELETE FROM people WHERE key = :key"), params)
                await connection.execute(text("""
                    DELETE FROM settings_revisions WHERE section = 'person_erasure' AND snapshot->>'key_hash' = :digest
                """), params)
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.skipif(os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires disposable PostgreSQL")
def test_household_memory_is_shared_and_survives_add_edit_remove_restore():
    """The Memory page edits household rows by the same routes as personal ones."""

    async def exercise():
        engine = create_async_engine(database_url())
        person = f"hh-{uuid4().hex[:10]}"
        marker = f"Synthetic household {uuid4().hex[:8]}"
        params = {"key": person, "marker": marker + "%"}
        app = create_app()
        app.state.db = engine
        app.dependency_overrides[auth.require_admin] = lambda: {"username": "test-admin", "role": "admin"}
        app.dependency_overrides[auth.session_user] = lambda: {"username": "test-admin", "role": "admin"}
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                created = await client.post("/admin/api/people", json={"key": person, "display_name": "Household check"})
                assert created.status_code == 201
                household = "/admin/api/people/household/memories"
                added = await client.post(household, json={"category": "fact", "content": marker})
                assert added.status_code == 201
                personal = await client.post(f"/admin/api/people/{person}/memories", json={
                    "category": "fact", "content": marker + " personal"})
                assert personal.status_code == 201
                async with engine.connect() as connection:
                    rows = (await connection.execute(text("""
                        SELECT scope, person, sensitivity FROM memories WHERE content LIKE :marker ORDER BY id
                    """), params)).all()
                assert [tuple(row) for row in rows] == [
                    ("household", "household", "normal"), ("person", person, "private"),
                ]
                listed = (await client.get(household, params={"query": marker})).json()
                assert [row["id"] for row in listed] == [added.json()["id"]]
                edited = await client.put(household, json={
                    "memory_id": added.json()["id"], "updated_at": listed[0]["updated_at"],
                    "content": marker + " edited", "category": "preference", "sensitivity": "normal",
                })
                assert edited.status_code == 200
                current = (await client.get(household, params={"query": marker})).json()[0]
                assert (current["content"], current["category"]) == (marker + " edited", "preference")
                removed = await client.post(household + "/forget", json={
                    "memory_id": current["id"], "updated_at": current["updated_at"]})
                assert removed.status_code == 200
                assert not (await client.get(household, params={"query": marker, "status": "active"})).json()
                gone = (await client.get(household, params={"query": marker, "status": "forgotten"})).json()
                assert [row["status"] for row in gone] == ["forgotten"]
                restored = await client.post(household + "/restore", json={
                    "memory_id": gone[0]["id"], "updated_at": gone[0]["updated_at"]})
                assert restored.status_code == 200
                active = (await client.get(household, params={"query": marker, "status": "active"})).json()
                assert [row["status"] for row in active] == ["active"]
                # A memory names the turn it was learned from, by the id the turn page opens.
                turn_uuid = uuid4()
                async with engine.begin() as connection:
                    turn = await connection.scalar(text("""
                        INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
                        VALUES (:turn, 'console', 'ok', 1, (SELECT min(id) FROM config_revisions),
                            '[]'::jsonb, '{}'::json) RETURNING id
                    """), {"turn": turn_uuid})
                    await connection.execute(text(
                        "UPDATE memories SET source_turn_id = :turn WHERE id = :id"),
                        {"turn": turn_uuid, "id": active[0]["id"]})
                linked = (await client.get(household, params={"query": marker})).json()
                assert [row["turn"] for row in linked] == [turn]
                inbox = (await client.get("/admin/api/people/memory-inbox")).json()
                assert [row["turn"] for row in inbox if row["id"] == active[0]["id"]] == [turn]
                # Forgotten leaves the unfiltered list too; only asking for it by name finds it.
                await client.post(household + "/forget", json={
                    "memory_id": linked[0]["id"], "updated_at": linked[0]["updated_at"]})
                assert not (await client.get(household, params={"query": marker})).json()
        finally:
            async with engine.begin() as connection:
                await connection.execute(text(
                    "DELETE FROM turns WHERE turn_id IN (SELECT source_turn_id FROM memories WHERE content LIKE :marker)"),
                    params)
                await connection.execute(text("DELETE FROM memories WHERE content LIKE :marker"), params)
                await connection.execute(text("DELETE FROM memories WHERE person = :key"), params)
                await connection.execute(text("DELETE FROM people WHERE key = :key"), params)
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.skipif(os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires disposable PostgreSQL")
def test_heard_voice_gets_a_profile_and_can_be_relinked():
    from biflok.conversation import SpeakerContext, Turn
    from biflok.identity import resolve

    async def exercise():
        engine = create_async_engine(database_url())
        voice = f"v{uuid4().hex[:10]}"
        other = f"o{uuid4().hex[:10]}"
        state = SimpleNamespace(db=engine)
        app = create_app()
        app.state.db = engine
        app.dependency_overrides[auth.require_admin] = lambda: {"username": "test-admin", "role": "admin"}
        turn = Turn(text="hello", satellite_id="assist_satellite.kitchen", area_id="kitchen",
                    speaker=SpeakerContext(status="recognized", id=voice, name="Robin", person=f"person.{voice}"))
        try:
            first = await resolve(turn, state, authenticated_ha=True)
            assert (first.person_key, first.trust, first.kind) == (voice, "recognized", "guest")
            await resolve(turn, state, authenticated_ha=True)
            probable = turn.model_copy(update={"speaker": SpeakerContext(status="probable", id=other)})
            assert (await resolve(probable, state, authenticated_ha=True)).person_key is None
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                heard = {(row["kind"], row["value"]): row for row in (await client.get("/admin/api/people/heard")).json()}
                assert heard[("speaker_id", voice)]["turn_count"] == 2
                assert heard[("speaker_id", voice)]["person_key"] == voice
                assert heard[("speaker_id", other)]["person_key"] is None
                created = await client.post("/admin/api/people/heard", json={
                    "kind": "speaker_id", "value": other,
                    "create": {"key": other, "display_name": "Sam", "gender": "female"},
                })
                assert created.status_code == 200
                assert (await client.get(f"/admin/api/people/{other}")).json()["gender"] == "female"
                assert (await client.post("/admin/api/people/heard", json={
                    "kind": "speaker_id", "value": voice})).status_code == 200
                hidden = await client.post("/admin/api/people/heard", json={
                    "kind": "speaker_id", "value": voice, "dismissed": True})
                assert hidden.status_code == 200
            # Unlinked and hidden: the voice is not re-linked automatically.
            assert (await resolve(turn, state, authenticated_ha=True)).person_key is None
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM heard_identities WHERE value IN (:a, :b)"), {"a": voice, "b": other})
                await connection.execute(text("DELETE FROM people WHERE key IN (:a, :b)"), {"a": voice, "b": other})
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.skipif(os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires disposable PostgreSQL")
def test_the_timeline_merges_turns_and_episodes_newest_first():
    """The admin view reads a person's turns and episodes together, and pages back by time."""

    async def exercise():
        engine = create_async_engine(database_url())
        person = f"tl-{uuid4().hex[:12]}"
        neighbour = f"tl-{uuid4().hex[:12]}"
        viewer = f"tl-viewer-{uuid4().hex[:8]}"
        app = create_app()
        app.state.db = engine
        identity = {"username": "test-admin", "role": "admin"}
        app.dependency_overrides[auth.require_admin] = lambda: {"username": "test-admin", "role": "admin"}
        app.dependency_overrides[auth.session_user] = lambda: identity
        try:
            async with engine.begin() as connection:
                for key in (person, neighbour):
                    await connection.execute(text("""
                        INSERT INTO people (key, display_name, kind, timezone) VALUES (:key, 'Timeline', 'adult', 'UTC')
                    """), {"key": key})
                await connection.execute(text("""
                    INSERT INTO person_identities (person_key, kind, value, trust)
                    VALUES (:key, 'console_user', :viewer, 'verified')
                """), {"key": neighbour, "viewer": viewer})
                for minutes, thread, channel, question in (
                    (30, f"p:{person}:mycroft", "matrix", "Oldest question"),
                    (10, "s:kitchen", "voice", "Newest question"),
                ):
                    await connection.execute(text("""
                        INSERT INTO conversation_turns (created_at, assistant_id, person_key, trust,
                            thread_key, channel, source, user_text, reply_text)
                        VALUES (now() - make_interval(mins => :minutes), 'mycroft', :key, 'verified',
                            :thread, :channel, 'ha', :question, 'Fixture reply')
                    """), {"minutes": minutes, "key": person, "thread": thread, "channel": channel,
                           "question": question})
                await connection.execute(text("""
                    INSERT INTO episodes (created_at, assistant_id, person_key, thread_key, started_at,
                        ended_at, turn_count, channels, title, summary, status)
                    VALUES (now() - interval '20 minutes', 'mycroft', :key, :thread,
                        now() - interval '40 minutes', now() - interval '20 minutes', 2,
                        ARRAY['matrix']::text[], 'Middle episode', 'Fixture summary', 'ready')
                """), {"key": person, "thread": f"p:{person}:mycroft"})
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                timeline = await client.get(f"/admin/api/people/{person}/timeline")
                assert timeline.status_code == 200, timeline.text
                rows = timeline.json()
                assert [row["kind"] for row in rows] == ["turn", "episode", "turn"]
                assert [row.get("user_text") or row.get("title") for row in rows] == [
                    "Newest question", "Middle episode", "Oldest question"]
                assert rows[2]["thread_key"] == f"p:{person}:mycroft"
                assert (await client.get(f"/admin/api/people/{person}/timeline",
                                         params={"limit": 2})).json() == rows[:2]
                older = (await client.get(f"/admin/api/people/{person}/timeline",
                                          params={"before": rows[1]["at"]})).json()
                assert [row["kind"] for row in older] == ["turn"]
                assert older[0]["user_text"] == "Oldest question"
                assert (await client.get(f"/admin/api/people/{person}/timeline",
                                         params={"limit": 0})).status_code == 422
                assert (await client.get("/admin/api/people/nobody-here/timeline")).status_code == 404
                identity.update(username=viewer, role="viewer")
                refused = await client.get(f"/admin/api/people/{person}/timeline")
                assert refused.status_code == 403
                assert "Timeline" not in refused.text
                assert (await client.get(f"/admin/api/people/{neighbour}/timeline")).json() == []
        finally:
            async with engine.begin() as connection:
                await forget_conversations(connection, [person, neighbour])
                await connection.execute(text(
                    "DELETE FROM person_identities WHERE person_key = ANY(CAST(:keys AS text[]))"),
                    {"keys": [person, neighbour]})
                await connection.execute(text(
                    "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                    {"keys": [person, neighbour]})
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.skipif(os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires disposable PostgreSQL")
def test_person_export_carries_new_store_watches_and_runs():
    async def exercise():
        engine = create_async_engine(database_url())
        person = f"alex-{uuid4().hex[:12]}"
        app = create_app()
        app.state.db = engine
        app.dependency_overrides[auth.require_admin] = lambda: {"username": "test-admin", "role": "admin"}
        try:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind) VALUES (:key, 'Alex', 'adult')
                """), {"key": person})
            store = WatchStore(engine)
            watch = await store.create(NewWatch(
                person_key=person, title="Export watch", instruction="Check the release page",
            ))
            run = await store.record_run(
                watch.id, outcome="failed", summary="Export watch failed", duration_ms=250,
            )
            async with engine.connect() as connection:
                assert await connection.scalar(text(
                    "SELECT count(*) FROM watches WHERE person_key = :key"), {"key": person}) == 0
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                exported = await client.get(f"/admin/api/people/{person}/export")
                assert exported.status_code == 200, exported.text
                sections = exported.json()
            assert [row["id"] for row in sections["watches"]] == [watch.id]
            assert set(sections["watches"][0]) == {
                "id", "person_key", "title", "instruction", "schedule_id", "tools", "condition",
                "match_hint", "state", "last_run_at", "last_result", "status", "expires_at",
                "max_runs", "runs", "created_at", "updated_at",
            }
            assert sections["watches"][0]["title"] == "Export watch"
            assert [row["id"] for row in sections["watch_runs"]] == [run.id]
            assert set(sections["watch_runs"][0]) == {
                "id", "watch_id", "started_at", "duration_ms", "outcome", "summary", "changed",
                "trace_turn_id", "occurrence",
            }
            assert sections["watch_runs"][0]["watch_id"] == watch.id
            assert (sections["watch_runs"][0]["outcome"], sections["watch_runs"][0]["summary"]) == (
                "failed", "Export watch failed")
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": person})
            await engine.dispose()

    asyncio.run(exercise())
