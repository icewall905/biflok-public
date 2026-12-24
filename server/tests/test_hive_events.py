"""W2-62 live event stream tests: publish, LISTEN/NOTIFY fan-out, SSE and call sites.

Every fixture is synthetic. Database tests use the disposable PostgreSQL server offered
by ``tools/fresh_install_db.py``. No live Home Assistant, Matrix, notification, GitHub,
registry, web or model request is made; runner model calls and probe fetches are stubbed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import re
import secrets
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from types import SimpleNamespace
import uuid
from uuid import uuid4
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import text

from biflok import auth
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.hive import actions, events, probes, runner, state
from biflok.hive.probes import runner_stage as probe_stage
from biflok.hive.context import CallContext
from biflok.hive.probes.base import Observation, ProbeContext
from biflok.hive.probes.rate import RateLimit

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    database,
    hive_db,
    requires_database,
    run,
)

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
EXPECTED_KINDS = {
    "run.started", "run.step", "run.finished", "probe.checked", "board.posted",
    "team.round", "research.status", "bee.state", "hive.paused",
}


@pytest.fixture
def clean_db(hive_db):
    async def clean():
        async with hive_db.begin() as connection:
            await connection.execute(text("DELETE FROM board_reactions"))
            await connection.execute(text("DELETE FROM board_posts"))
            await connection.execute(text("DELETE FROM board_threads"))
            await connection.execute(text("""
                DELETE FROM probe_state WHERE automation_id IN (
                    SELECT id FROM automations
                    WHERE person_key LIKE 'events-%' OR bee_id LIKE 'events-%'
                )
            """))
            await connection.execute(text("""
                DELETE FROM run_steps WHERE run_id IN (
                    SELECT r.id FROM automation_runs r JOIN automations a ON a.id = r.automation_id
                    WHERE a.person_key LIKE 'events-%' OR a.bee_id LIKE 'events-%'
                )
            """))
            await connection.execute(text("""
                DELETE FROM automation_runs WHERE automation_id IN (
                    SELECT id FROM automations
                    WHERE person_key LIKE 'events-%' OR bee_id LIKE 'events-%'
                )
            """))
            await connection.execute(text("""
                DELETE FROM automations
                WHERE person_key LIKE 'events-%' OR bee_id LIKE 'events-%'
            """))
            await connection.execute(text("DELETE FROM bees WHERE id LIKE 'events-%'"))
            await connection.execute(text("DELETE FROM admin_sessions WHERE username LIKE 'events-%'"))
            await connection.execute(text("DELETE FROM local_users WHERE username LIKE 'events-%'"))
            await connection.execute(text("DELETE FROM person_identities WHERE person_key LIKE 'events-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'events-%'"))
        state.reset_state_tracking()

    run(clean())
    yield hive_db
    run(clean())


async def make_person(engine, *, role: str | None = None, username: str | None = None):
    key = f"events-person-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone)
            VALUES (:key, 'Events fixture', 'adult', 'UTC')
        """), {"key": key})
        if role is not None:
            username = username or f"events-user-{uuid4().hex[:8]}"
            await connection.execute(text("""
                INSERT INTO local_users (username, password_hash, role)
                VALUES (:username, 'fixture-hash', :role)
            """), {"username": username, "role": role})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": key, "username": username})
    return key, username


async def make_bee(engine, *, bee_id: str | None = None) -> str:
    bee_id = bee_id or f"events-bee-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                model_role, tool_grants, budget, enabled, rev)
            VALUES (:id, 'Events Bee', 'worker', 'worker', 'honey', 'Fixture bee.',
                ARRAY[]::text[], '', 'primary', ARRAY[]::text[], '{}'::jsonb, true, 1)
        """), {"id": bee_id})
    return bee_id


async def make_automation(engine, owner: str, bee_id: str, *, probe=None) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automations (
                slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                condition, delivery, state, status, probe, rev
            ) VALUES (
                :slug, :owner, 'Events fixture', 'watch', :bee, 'Check the fixture.',
                ARRAY[]::text[], CAST(:trigger AS jsonb), 'change',
                CAST(:delivery AS jsonb), '{}'::jsonb, 'active',
                CAST(:probe AS jsonb), 1
            ) RETURNING id
        """), {
            "slug": f"events-auto-{uuid4().hex[:8]}", "owner": owner, "bee": bee_id,
            "trigger": json.dumps({"type": "manual"}),
            "delivery": json.dumps({"mode": "silent", "channels": None, "quiet_hours": True}),
            "probe": json.dumps(probe) if probe is not None else None,
        }))


class RecordingConnection:
    def __init__(self, calls):
        self.calls = calls

    async def execute(self, statement, params):
        self.calls.append((str(statement), dict(params)))
        return None


class RecordingEngine:
    def __init__(self):
        self.calls = []

    @asynccontextmanager
    async def begin(self):
        yield RecordingConnection(self.calls)


class BrokenEngine:
    @asynccontextmanager
    async def begin(self):
        raise RuntimeError("synthetic publish failure")
        yield  # pragma: no cover


def capture_publish():
    captured = []

    async def capture(engine, kind, data, *, person_key=None):
        captured.append({"engine": engine, "kind": kind, "data": data, "person_key": person_key})

    return captured, capture


async def next_frame(stream, timeout: float = 5.0) -> str:
    return await asyncio.wait_for(anext(stream), timeout)


def parse_event_frame(frame: str) -> tuple[dict[str, str], dict]:
    lines = frame.strip().splitlines()
    fields = {}
    for line in lines:
        name, _, value = line.partition(": ")
        fields[name] = value
    return fields, json.loads(fields["data"])


# ---------------------------------------------------------------------------
# Pure publish behaviour.
# ---------------------------------------------------------------------------


def test_event_kinds_and_publish_payload_id_and_json():
    assert EXPECTED_KINDS <= set(events.EVENT_KINDS)
    assert len(set(events.EVENT_KINDS)) == len(events.EVENT_KINDS)

    async def scenario():
        engine = RecordingEngine()
        await events.publish(engine, "run.started", {"run_id": 7, "name": "Hivetest"}, person_key="p1")
        await events.publish(None, "run.started", {"run_id": 8})
        await events.publish(engine, "run.started", {"run_id": 9}, person_key=None)
        assert len(engine.calls) == 2
        statement, params = engine.calls[0]
        assert "pg_notify" in statement
        payload = json.loads(params["payload"])
        assert set(payload) == {"id", "kind", "at", "person_key", "data"}
        assert re.fullmatch(r"[0-9a-f]{8}-\d+", payload["id"])
        assert payload["kind"] == "run.started"
        assert payload["person_key"] == "p1"
        assert payload["data"] == {"run_id": 7, "name": "Hivetest"}
        assert "Hivetest" in params["payload"]
        assert datetime.fromisoformat(payload["at"]).tzinfo is not None
        second = json.loads(engine.calls[1][1]["payload"])
        assert second["id"].split("-")[0] == payload["id"].split("-")[0]
        assert int(second["id"].split("-")[1]) == int(payload["id"].split("-")[1]) + 1
        assert len(params["payload"].encode("utf-8")) <= events.MAX_EVENT_BYTES

    run(scenario())


def test_publish_truncates_oversized_data_under_notify_limit():
    async def scenario():
        engine = RecordingEngine()
        await events.publish(engine, "run.finished", {"summary": "x" * 20_000})
        payload = engine.calls[0][1]["payload"]
        assert len(payload.encode("utf-8")) <= 8000
        parsed = json.loads(payload)
        assert parsed["kind"] == "run.finished"
        assert len(parsed["data"]["summary"]) < 500
        assert parsed["data"]["summary"].endswith("…")

    run(scenario())


def test_publish_unknown_kind_is_ignored_and_logged(caplog):
    async def scenario():
        engine = RecordingEngine()
        with caplog.at_level(logging.WARNING, logger="biflok.hive.events"):
            await events.publish(engine, "not.a.kind", {"x": 1})
        assert engine.calls == []
        assert any("not.a.kind" in item.message for item in caplog.records)

    run(scenario())


def test_publish_failure_is_swallowed_and_logged_once_per_minute(caplog, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(events, "monotonic", lambda: clock[0])
    monkeypatch.setattr(events, "_last_failure_log", None)

    async def scenario():
        with caplog.at_level(logging.WARNING, logger="biflok.hive.events"):
            assert await events.publish(BrokenEngine(), "run.started", {"run_id": 1}) is None
            assert await events.publish(BrokenEngine(), "run.started", {"run_id": 2}) is None
            warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
            assert len(warnings) == 1
            clock[0] += 61.0
            assert await events.publish(BrokenEngine(), "run.started", {"run_id": 3}) is None
            warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
            assert len(warnings) == 2

    run(scenario())


# ---------------------------------------------------------------------------
# Real Postgres LISTEN/NOTIFY and SSE hub behaviour.
# ---------------------------------------------------------------------------


@requires_database
def test_publish_reaches_listen_subscriber_with_sse_frames(clean_db):
    async def scenario():
        hub = events.EventHub(clean_db, ping_interval=30.0)
        await hub.start()
        stream = None
        try:
            subscriber = await hub.subscribe(is_admin=True, person_key=None)
            stream = hub.stream(subscriber)
            await events.publish(clean_db, "run.started", {
                "run_id": 42, "automation_id": 3, "bee_id": "monitor",
            }, person_key="events-owner")
            frame = await next_frame(stream)
            fields, payload = parse_event_frame(frame)
            assert fields["id"] == payload["id"]
            assert fields["event"] == "run.started"
            assert payload["person_key"] == "events-owner"
            assert payload["data"] == {
                "run_id": 42, "automation_id": 3, "bee_id": "monitor",
            }
            assert frame.endswith("\n\n")
        finally:
            if stream is not None:
                await stream.aclose()
            await hub.aclose()

    run(scenario())


@requires_database
def test_subscriber_person_filtering(clean_db):
    async def scenario():
        hub = events.EventHub(clean_db, ping_interval=30.0)
        await hub.start()
        streams = []
        try:
            admin = await hub.subscribe(is_admin=True, person_key=None)
            alice = await hub.subscribe(is_admin=False, person_key="events-alice")
            bob = await hub.subscribe(is_admin=False, person_key="events-bob")
            admin_stream = hub.stream(admin)
            alice_stream = hub.stream(alice)
            bob_stream = hub.stream(bob)
            streams = [admin_stream, alice_stream, bob_stream]

            await events.publish(clean_db, "run.started", {"tag": "household"}, person_key=None)
            await events.publish(clean_db, "run.started", {"tag": "alice"}, person_key="events-alice")
            await events.publish(clean_db, "run.started", {"tag": "bob"}, person_key="events-bob")
            await events.publish(clean_db, "run.started", {"tag": "sentinel"}, person_key=None)

            admin_tags = []
            for _ in range(4):
                _, payload = parse_event_frame(await next_frame(admin_stream))
                admin_tags.append(payload["data"]["tag"])
            assert admin_tags == ["household", "alice", "bob", "sentinel"]

            alice_tags = []
            for _ in range(3):
                _, payload = parse_event_frame(await next_frame(alice_stream))
                alice_tags.append(payload["data"]["tag"])
            assert alice_tags == ["household", "alice", "sentinel"]
            assert "bob" not in alice_tags

            bob_tags = []
            for _ in range(3):
                _, payload = parse_event_frame(await next_frame(bob_stream))
                bob_tags.append(payload["data"]["tag"])
            assert bob_tags == ["household", "bob", "sentinel"]
            assert "alice" not in bob_tags
        finally:
            for stream in streams:
                await stream.aclose()
            await hub.aclose()

    run(scenario())


@requires_database
def test_slow_client_gets_reset_and_is_dropped_without_affecting_others(clean_db):
    async def scenario():
        hub = events.EventHub(clean_db, queue_size=2, ping_interval=30.0)
        await hub.start()
        slow_stream = fast_stream = None
        try:
            slow = await hub.subscribe(is_admin=True, person_key=None)
            fast = await hub.subscribe(is_admin=True, person_key=None)
            slow_stream = hub.stream(slow)
            fast_stream = hub.stream(fast)

            for index in range(4):
                await events.publish(clean_db, "run.step", {"n": index})
                frame = await next_frame(fast_stream)
                _, payload = parse_event_frame(frame)
                assert payload["data"]["n"] == index

            assert slow.overflowed.is_set()
            assert slow not in hub.subscribers
            reset = await next_frame(slow_stream)
            assert reset == "event: reset\ndata: {}\n\n"
            with pytest.raises(StopAsyncIteration):
                await next_frame(slow_stream, timeout=1.0)

            await events.publish(clean_db, "run.finished", {"n": 4})
            frame = await next_frame(fast_stream)
            _, payload = parse_event_frame(frame)
            assert payload["data"]["n"] == 4
        finally:
            for stream in (slow_stream, fast_stream):
                if stream is not None:
                    await stream.aclose()
            await hub.aclose()

    run(scenario())


@requires_database
def test_sse_ping_and_last_event_id_reset(clean_db):
    async def scenario():
        hub = events.EventHub(clean_db, ping_interval=0.05)
        await hub.start()
        stream = None
        try:
            subscriber = await hub.subscribe(is_admin=True, person_key=None)
            stream = hub.stream(subscriber)
            ping = await next_frame(stream)
            assert ping == ": ping\n\n"
            await stream.aclose()

            subscriber = await hub.subscribe(is_admin=True, person_key=None)
            stream = hub.stream(subscriber, last_event_id="fixture-boot-7")
            reset = await next_frame(stream)
            assert reset == "event: reset\ndata: {}\n\n"
            await events.publish(clean_db, "run.step", {"n": 1})
            # Tiny ping interval may interleave a ping before the event.
            frame = await next_frame(stream)
            while frame == ": ping\n\n":
                frame = await next_frame(stream)
            _, payload = parse_event_frame(frame)
            assert payload["data"] == {"n": 1}
        finally:
            if stream is not None:
                await stream.aclose()
            await hub.aclose()

    run(scenario())


# ---------------------------------------------------------------------------
# SSE console endpoint: auth, headers, person resolution and filtering.
# ---------------------------------------------------------------------------


async def asgi_stream_first(app, path: str, headers: dict[str, str], *, after_start=None):
    """Run one raw ASGI GET and return status, headers and body chunks until disconnect."""
    response: dict = {}
    response_started = asyncio.Event()
    first_body = asyncio.Event()
    disconnected = asyncio.Event()
    request_sent = False
    chunks: list[bytes] = []

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            response["status"] = message["status"]
            response["headers"] = {
                key.decode().lower(): value.decode()
                for key, value in message.get("headers", [])
            }
            response_started.set()
        elif message["type"] == "http.response.body":
            body = message.get("body", b"")
            if body:
                chunks.append(body)
                first_body.set()
            if not message.get("more_body", False):
                response["done"] = True
                first_body.set()

    raw_headers = [
        (key.lower().encode(), value.encode()) for key, value in headers.items()
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": raw_headers,
        "client": ("fixture", 12345),
        "server": ("biflok.test", 443),
    }
    task = asyncio.create_task(app(scope, receive, send))
    try:
        await asyncio.wait_for(response_started.wait(), 5)
        if after_start is not None and response.get("status") == 200:
            await after_start()
        await asyncio.wait_for(first_body.wait(), 5)
        disconnected.set()
        try:
            await asyncio.wait_for(task, 2)
        except TimeoutError:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    return response.get("status"), response.get("headers", {}), b"".join(chunks)


def _test_app(engine):
    app = create_app()
    app.state.db = engine
    app.state.configured_tools = []
    app.state.settings = Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        tools_enabled=False,
        tool_rounds=2,
    )
    return app


@requires_database
def test_sse_endpoint_auth_headers_and_person_filtering(clean_db):
    async def scenario():
        alice, alice_user = await make_person(clean_db, role="viewer")
        admin, admin_user = await make_person(clean_db, role="admin")
        tokens = {}
        async with clean_db.begin() as connection:
            for key, username in (("alice", alice_user), ("admin", admin_user)):
                token = secrets.token_urlsafe(32)
                tokens[key] = token
                await connection.execute(text("""
                    INSERT INTO admin_sessions (token_hash, username, expires_at)
                    VALUES (:hash, :username, now() + interval '1 day')
                """), {"hash": auth.digest(token), "username": username})

        app = _test_app(clean_db)
        hub = events.EventHub(clean_db, ping_interval=30.0)
        app.state.hive_events = hub
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
            ) as client:
                unauth = await client.get("/admin/api/hive/events")
                assert unauth.status_code in (401, 403)
        finally:
            await hub.aclose()

        hub = events.EventHub(clean_db, ping_interval=30.0)
        app.state.hive_events = hub
        try:
            async def publish_bob_then_household():
                await events.publish(clean_db, "run.started", {"tag": "bob"}, person_key="events-other")
                await events.publish(clean_db, "run.started", {"tag": "household"}, person_key=None)

            status, headers, body = await asgi_stream_first(
                app, "/admin/api/hive/events",
                {"cookie": f"biflok_session={tokens['alice']}"},
                after_start=publish_bob_then_household,
            )
            assert status == 200
            assert headers["content-type"].startswith("text/event-stream")
            assert headers["x-accel-buffering"] == "no"
            text_body = body.decode()
            assert "event: run.started" in text_body
            _, payload = parse_event_frame(text_body.split("\n\n")[0] + "\n\n")
            assert payload["data"]["tag"] == "household"
            assert payload["person_key"] is None

            async def publish_bob_then_household_admin():
                await events.publish(clean_db, "run.started", {"tag": "bob-admin"}, person_key="events-other")
                await events.publish(clean_db, "run.started", {"tag": "household-admin"}, person_key=None)

            status, headers, body = await asgi_stream_first(
                app, "/admin/api/hive/events",
                {"cookie": f"biflok_session={tokens['admin']}"},
                after_start=publish_bob_then_household_admin,
            )
            assert status == 200
            _, payload = parse_event_frame(body.decode().split("\n\n")[0] + "\n\n")
            assert payload["data"]["tag"] == "bob-admin"
            assert payload["person_key"] == "events-other"

            # Reconnect with Last-Event-ID gets an immediate reset frame.
            async def noop():
                return None

            status, headers, body = await asgi_stream_first(
                app, "/admin/api/hive/events",
                {"cookie": f"biflok_session={tokens['admin']}", "last-event-id": "fixture-1"},
                after_start=noop,
            )
            assert status == 200
            assert body.decode().startswith("event: reset\ndata: {}\n\n")
        finally:
            await hub.aclose()

    run(scenario())


# ---------------------------------------------------------------------------
# Call sites.
# ---------------------------------------------------------------------------


@requires_database
def test_runner_publishes_run_started_step_finished(clean_db):
    async def scenario():
        owner, _ = await make_person(clean_db)
        bee = await make_bee(clean_db)
        automation_id = await make_automation(clean_db, owner, bee)

        async def fake_instruction(state, person_key, instruction, tool_ids, budget=None, **kwargs):
            return {
                "summary": "Checked the fixture.", "status": "Checked the fixture.",
                "facts": {}, "changed": False, "notify": False, "message": "",
                "structured": True, "outcome": "success", "trace_id": None,
            }

        captured, capture = capture_publish()
        with patch.object(runner, "run_instruction", fake_instruction), patch.object(
            events, "publish", capture,
        ):
            result = await runner.run_automation(SimpleNamespace(db=clean_db), automation_id)
        assert result is not None and result.outcome == "success"
        kinds = [item["kind"] for item in captured]
        assert "run.started" in kinds and "run.step" in kinds and "run.finished" in kinds
        assert kinds.index("run.started") < kinds.index("run.step") < kinds.index("run.finished")
        assert all(item["person_key"] == owner for item in captured)
        started = next(item for item in captured if item["kind"] == "run.started")
        assert started["data"]["run_id"] == result.id
        assert started["data"]["automation_id"] == automation_id
        assert started["data"]["bee_id"] == bee
        step = next(item for item in captured if item["kind"] == "run.step")
        assert step["data"]["run_id"] == result.id
        assert {"kind", "name", "ok", "seq"} <= set(step["data"])
        finished = next(item for item in captured if item["kind"] == "run.finished")
        assert finished["data"]["outcome"] == "success"
        assert finished["data"]["run_id"] == result.id

    run(scenario())


@requires_database
def test_probe_stage_publishes_probe_checked(clean_db):
    class FakeKind:
        name = "events_fixture"
        spec = __import__("biflok.hive.schema", fromlist=["ProbeSpec"]).ProbeSpec
        rate = RateLimit(calls=100, per_seconds=60)

        async def fetch(self, spec, http, ctx: ProbeContext) -> Observation:
            assert isinstance(ctx, ProbeContext)
            return Observation(value={"version": "1"}, display="v1 synthetic")

        def compare(self, before, after, spec):
            return None

    kind = FakeKind()
    probes.KINDS[kind.name] = kind
    probes.reset(kind.name)
    try:
        async def scenario():
            owner, _ = await make_person(clean_db)
            bee = await make_bee(clean_db)
            automation_id = await make_automation(
                clean_db, owner, bee, probe={"kind": kind.name},
            )
            automation = SimpleNamespace(
                id=automation_id, person_key=owner, probe={"kind": kind.name},
                match_hint=None,
            )
            captured, capture = capture_publish()
            with patch.object(events, "publish", capture):
                result = await probe_stage.run_probe(
                    SimpleNamespace(db=clean_db), automation,
                )
            assert result.outcome == "baseline"
            checked = [item for item in captured if item["kind"] == "probe.checked"]
            assert len(checked) == 1
            assert checked[0]["person_key"] == owner
            assert checked[0]["data"]["automation_id"] == automation_id
            assert checked[0]["data"]["kind"] == kind.name
            assert checked[0]["data"]["outcome"] == "baseline"
            assert "summary" in checked[0]["data"]

        run(scenario())
    finally:
        probes.KINDS.pop(kind.name, None)
        probes.reset(kind.name)


@requires_database
def test_board_post_and_reply_publish_board_posted(clean_db):
    async def scenario():
        alice, _ = await make_person(clean_db)
        bob, _ = await make_person(clean_db)
        alice_ctx = CallContext.for_person(alice, engine=clean_db)
        bob_ctx = CallContext.for_person(bob, engine=clean_db)
        captured, capture = capture_publish()
        with patch.object(events, "publish", capture):
            household = await actions.call("board.post", {
                "topic": "Events household", "body": "Hello all",
            }, alice_ctx)
            private = await actions.call("board.post", {
                "topic": "Events private", "body": "For Alice", "visibility": "person",
            }, alice_ctx)
            reply = await actions.call("board.reply", {
                "post_id": household["post_id"], "body": "A reply",
            }, bob_ctx)
            private_reply = await actions.call("board.reply", {
                "post_id": private["post_id"], "body": "Private reply",
            }, alice_ctx)
        posted = [item for item in captured if item["kind"] == "board.posted"]
        assert len(posted) == 4
        first, private_event, reply_event, private_reply_event = posted
        assert first["person_key"] is None
        assert first["data"]["thread_id"] == household["thread_id"]
        assert first["data"]["post_id"] == household["post_id"]
        assert first["data"]["author"] == {"kind": "person", "ref": alice}
        assert first["data"]["topic"] == "Events household"
        assert private_event["person_key"] == alice
        assert private_event["data"]["thread_id"] == private["thread_id"]
        assert reply_event["person_key"] is None
        assert reply_event["data"]["post_id"] == reply["post_id"]
        assert reply_event["data"]["author"] == {"kind": "person", "ref": bob}
        assert private_reply_event["person_key"] == alice
        assert private_reply_event["data"]["post_id"] == private_reply["post_id"]

    run(scenario())


@requires_database
def test_save_hive_settings_publishes_pause_changes_only(clean_db):
    async def scenario():
        captured, capture = capture_publish()
        with patch.object(events, "publish", capture):
            await runner.save_hive_settings(
                clean_db, "events-admin", runner.HiveSettings(paused=False),
            )
            await runner.save_hive_settings(
                clean_db, "events-admin", runner.HiveSettings(paused=True),
            )
            await runner.save_hive_settings(
                clean_db, "events-admin", runner.HiveSettings(paused=True),
            )
            await runner.save_hive_settings(
                clean_db, "events-admin", runner.HiveSettings(paused=False),
            )
        paused = [item for item in captured if item["kind"] == "hive.paused"]
        assert [item["data"] for item in paused] == [{"paused": True}, {"paused": False}]
        assert all(item["person_key"] is None for item in paused)

    run(scenario())


@requires_database
def test_bee_state_changes_publish_bee_state(clean_db):
    async def scenario():
        owner, _ = await make_person(clean_db)
        bee = await make_bee(clean_db)
        automation_id = await make_automation(clean_db, owner, bee)
        state.reset_state_tracking()
        captured, capture = capture_publish()
        with patch.object(events, "publish", capture):
            first = {item["id"]: item for item in await state.bee_states(clean_db)}
            assert first[bee]["state"] == "idle"
            again = await state.bee_states(clean_db)
            assert again
        bee_events = [
            item for item in captured
            if item["kind"] == "bee.state" and item["data"]["bee_id"] == bee
        ]
        assert len(bee_events) == 1
        assert bee_events[0]["person_key"] is None
        assert bee_events[0]["data"]["state"] == "idle"
        assert set(bee_events[0]["data"]) >= {"bee_id", "state", "text", "mood"}

        async with clean_db.begin() as connection:
            await connection.execute(text("""
                INSERT INTO automation_runs (
                    automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                    started_at, finished_at, outcome, summary
                ) VALUES (:automation, 1, :bee, 1, 'manual', now(), NULL,
                          'cancelled', 'Private running summary')
            """), {"automation": automation_id, "bee": bee})
        captured2, capture2 = capture_publish()
        with patch.object(events, "publish", capture2):
            running = {item["id"]: item for item in await state.bee_states(clean_db)}
        assert running[bee]["state"] == "running"
        changed = [
            item for item in captured2
            if item["kind"] == "bee.state" and item["data"]["bee_id"] == bee
        ]
        assert len(changed) == 1
        assert changed[0]["data"]["state"] == "running"
        assert changed[0]["data"]["text"] == "Private running summary"
        assert changed[0]["person_key"] == owner

    run(scenario())
