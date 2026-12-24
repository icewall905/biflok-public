"""The Home page's two endpoints: who may read them, and that no source can fail them.

The status pills and every card are stubbed here: no test in this file reaches a model
endpoint, Home Assistant, the speech backends or the homelab hub. The speech probes belong
to workstream A's module, so the autouse fixture replaces the wrapper the overview calls
before any test can ask the real one.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, matrix_bot, overview, settings_store
from biflok.accounts import AccountStore, NewAccount
from biflok.api import create_app
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.settings_store import HomeAssistantSettings, SecretBox, VoiceIdSettings
from biflok.watches import NewWatch, WatchStore

ME = "/admin/api/me"
WORKBENCH = "/admin/api/workbench"
API_KEY = "overview-fixture-key"
PROBE_FIELDS = {"id", "label", "group", "state", "latency_ms", "detail", "checked_at"}
GROUPS = {"core", "models", "voice", "home", "messaging", "lab"}
requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)
BRIEF = {
    "generated_at": "2026-12-12T07:00:00Z",
    "act_now": {"count": 4, "items": [
        {"what": "Disk full", "host": "nas-1", "severity": "high"},
        {"what": "Certificate expiring", "service": "vault"},
        {"what": "Backup stale", "host": "pve-2"},
        {"what": "A fourth item", "host": "pve-3"},
    ]},
    "needs_hugo": {"count": 2, "items": []},
}


class BrokenEngine:
    """A database that is not there, which every guarded block has to survive."""

    def connect(self):
        raise RuntimeError("no database")

    def begin(self):
        raise RuntimeError("no database")

    async def dispose(self):
        return None


def model_endpoint(request: httpx.Request) -> httpx.Response:
    """The only HTTP any test here allows: the model endpoints' own model lists."""
    if request.url.host in {"model.test", "fallback.test"}:
        return httpx.Response(200, json={"data": [{"id": "fixture"}, {"id": "other"}]})
    raise AssertionError(f"the overview called {request.url}")


def deployment(**changes) -> "object":
    """An app holding a stub for every source: no database and no network."""
    saved = Settings(
        api_key=API_KEY, primary=Backend(url="http://model.test/v1", model="fixture"),
        fallback=changes.pop("fallback", Backend(url="http://fallback.test/v1", model="fixture")),
        **changes,
    )
    app = create_app()
    app.state.settings = saved
    app.state.db = BrokenEngine()
    app.state.bridge = BridgeCache()
    app.state.secret_box = SecretBox(None)
    app.state.overview_transport = httpx.MockTransport(model_endpoint)
    return app


@asynccontextmanager
async def signed_in(app, *, username="fixture", role="viewer"):
    app.dependency_overrides[auth.session_user] = lambda: {"username": username, "role": role}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://console.test") as api:
        yield api


@pytest.fixture(autouse=True)
def silent_speech(monkeypatch):
    """The speech probes are workstream A's module; these tests never call the real one."""
    async def probes(state):
        return (overview.probe("voice.stt", "Speech to text", "voice", "off",
                               detail="Speech is not configured."),
                overview.probe("voice.tts", "Text to speech", "voice", "off",
                               detail="Speech is not configured."))
    monkeypatch.setattr(overview, "voice_probes", probes)


def test_a_basic_sign_in_is_refused_the_operations_page():
    async def exercise():
        async with signed_in(deployment(), role="viewer") as api:
            response = await api.get(WORKBENCH + "/overview")
            assert response.status_code == 403
            assert "Administrator" in response.json()["detail"]

    asyncio.run(exercise())


def test_the_operations_page_publishes_every_probe_around_a_broken_database():
    async def exercise():
        async with signed_in(deployment(timezone="Europe/Copenhagen"), role="admin") as api:
            response = await api.get(WORKBENCH + "/overview")
            assert response.status_code == 200, response.text
            body = response.json()
            assert [row["id"] for row in body["services"]][:6] == [
                "core.database", "core.worker", "core.release",
                "model.primary", "model.fallback", "model.routing",
            ]
            states = {row["id"]: row["state"] for row in body["services"]}
            assert states["core.database"] == "down"
            assert states["core.worker"] == "down"
            assert states["core.release"] == "up"
            assert states["model.primary"] == "up"
            assert states["model.fallback"] == "up"
            assert states["model.routing"] == "up"
            # Every block the broken database touches is a gap, not a failed page.
            assert body["today"] is None
            assert body["now"] is None
            assert body["hourly"] is None
            assert body["last_7d"] is None
            assert body["household"] is None
            assert body["release"] == "local"
            assert isinstance(body["uptime_s"], float)
    asyncio.run(exercise())


def test_every_probe_carries_the_c3_fields():
    async def exercise():
        rows = await overview.probes(deployment().state)
        assert len(rows) == 19
        for row in rows:
            assert set(row) == PROBE_FIELDS, row["id"]
            assert row["state"] in {"up", "degraded", "down", "off"}, row["id"]
            assert row["group"] in GROUPS, row["id"]
            assert datetime.fromisoformat(row["checked_at"]).tzinfo is not None
    asyncio.run(exercise())


def test_a_probe_that_raises_leaves_two_down_pills_not_an_error(monkeypatch):
    async def broken(state):
        raise RuntimeError("the speech backend is broken")

    monkeypatch.setattr(overview, "voice_probes", broken)

    async def exercise():
        async with signed_in(deployment(), role="admin") as api:
            response = await api.get(WORKBENCH + "/overview")
            assert response.status_code == 200, response.text
            states = {row["id"]: row["state"] for row in response.json()["services"]}
            assert states["voice.stt"] == "down"
            assert states["voice.tts"] == "down"
    asyncio.run(exercise())


def test_a_block_that_raises_is_a_gap_and_the_rest_stands(monkeypatch):
    async def broken(state):
        raise RuntimeError("the counts are broken")

    monkeypatch.setattr(overview, "today_block", broken)

    async def exercise():
        async with signed_in(deployment(), role="admin") as api:
            response = await api.get(WORKBENCH + "/overview")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["today"] is None
            assert body["services"]
            assert body["release"] == "local"
    asyncio.run(exercise())


def test_a_source_that_is_not_configured_says_off(monkeypatch):
    async def no_home(engine, box):
        return HomeAssistantSettings()

    async def no_sections(engine):
        return ({}, {"enabled": False, "mode": "allowlist"})

    async def no_matrix(engine, box):
        return matrix_bot.MatrixBotSettings()

    async def no_voice_id(engine, box):
        return VoiceIdSettings()

    monkeypatch.setattr(settings_store, "read_home_assistant", no_home)
    monkeypatch.setattr(settings_store, "public_home_assistant_sections", no_sections)
    monkeypatch.setattr(matrix_bot, "read_matrix_bot", no_matrix)
    monkeypatch.setattr(settings_store, "read_voice_id", no_voice_id)

    async def exercise():
        states = {row["id"]: row["state"] for row in await overview.probes(deployment(fallback=None).state)}
        for identifier in ("home.assistant", "home.bridge", "home.control", "messaging.matrix",
                           "voice.voice_id", "model.fallback", "lab.web_search", "lab.browser", "lab.mcp"):
            assert states[identifier] == "off", identifier
        assert states["model.primary"] == "up"
        assert states["messaging.channels"] == "down"
    asyncio.run(exercise())


def test_the_probes_are_cached_for_half_a_minute_and_fresh_measures_again(monkeypatch):
    calls = []

    async def counted(state):
        calls.append(state)
        return [overview.probe("core.database", "Database", "core")]

    monkeypatch.setattr(overview, "probes", counted)

    async def exercise():
        state = deployment().state
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        first = await overview.services(request)
        second = await overview.services(request)
        assert first == second and first is second
        assert len(calls) == 1
        await overview.services(request, fresh=True)
        assert len(calls) == 2
    asyncio.run(exercise())


def test_the_in_flight_counter_rises_and_falls_with_a_conversation():
    async def exercise():
        state = SimpleNamespace()
        assert overview.in_flight(state).count == 0
        async with overview.tracking(state):
            assert overview.in_flight(state).count == 1
            with pytest.raises(RuntimeError):
                async with overview.tracking(state):
                    assert overview.in_flight(state).count == 2
                    raise RuntimeError("a turn that failed")
            assert overview.in_flight(state).count == 1
        assert overview.in_flight(state).count == 0
    asyncio.run(exercise())


def test_a_streamed_turn_is_counted_while_it_is_being_read():
    async def turn():
        for part in ("one", "two"):
            yield part

    async def exercise():
        state = SimpleNamespace()
        seen = []
        async for part in overview.counted(state, turn()):
            seen.append((part, overview.in_flight(state).count))
        assert seen == [("one", 1), ("two", 1)]
        assert overview.in_flight(state).count == 0
    asyncio.run(exercise())


def test_the_greeting_knows_the_parts_of_the_day():
    noon = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    assert [overview.part_of_day(noon.replace(hour=hour)) for hour in (6, 13, 19, 23)] == [
        "morning", "afternoon", "evening", "night",
    ]


def test_the_homelab_view_keeps_three_act_now_items():
    assert overview.lab_view(BRIEF) == {
        "connected": True,
        "act_now": 4,
        "needs_you": 2,
        "top": [{"title": "Disk full", "ref": "nas-1"},
                {"title": "Certificate expiring", "ref": "vault"},
                {"title": "Backup stale", "ref": "pve-2"}],
    }
    assert overview.lab_view({})["act_now"] == 0


def test_a_weather_description_draws_one_icon():
    assert overview.icon_for("light rain") == "rain"
    assert overview.icon_for("clear sky") == "sun"
    assert overview.icon_for("overcast clouds") == "cloud"
    assert overview.icon_for("thunderstorm with heavy rain") == "storm"
    assert overview.icon_for("fog") == "fog"
    assert overview.icon_for(None) == "cloud"


def test_a_forecast_is_read_in_celsius_whatever_it_was_asked_in():
    assert overview.celsius(20, "metric") == 20
    assert overview.celsius(68, "imperial") == pytest.approx(20)
    assert overview.celsius(293.15, "standard") == pytest.approx(20)
    with pytest.raises(ValueError):
        overview.celsius("warm", "metric")


class Console:
    """Two signed-in people over the disposable database, and their own fixture rows."""

    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.box = SecretBox(Fernet.generate_key().decode())
        self.app = create_app()
        self.app.state.settings = Settings(
            api_key=API_KEY, primary=Backend(url="http://model.test/v1", model="fixture"),
            timezone="Europe/Copenhagen",
        )
        self.app.state.db = self.engine
        self.app.state.bridge = BridgeCache()
        self.app.state.secret_box = self.box
        self.app.state.overview_transport = httpx.MockTransport(model_endpoint)
        self.adult = f"overview-adult-{uuid4().hex[:8]}"
        self.child = f"overview-child-{uuid4().hex[:8]}"
        self.usernames = [f"overview-account-{uuid4().hex[:8]}" for _ in range(3)]
        self.turns = []

    async def __aenter__(self):
        async with self.engine.begin() as connection:
            for key, name, kind, username in (
                (self.adult, "Overview adult", "adult", self.usernames[0]),
                (self.child, "Overview child", "child", self.usernames[1]),
            ):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone, language)
                    VALUES (:key, :name, :kind, 'Europe/Copenhagen', 'da')
                """), {"key": key, "name": name, "kind": kind})
                await connection.execute(text("""
                    INSERT INTO person_identities (person_key, kind, value, trust)
                    VALUES (:key, 'console_user', :username, 'verified')
                """), {"key": key, "username": username})
            await connection.execute(text("""
                INSERT INTO memories (person, category, content, status, scope)
                VALUES (:key, 'fact', 'Overview fixture', 'pending', 'person')
            """), {"key": self.adult})
        await AccountStore(self.engine, self.box).create(NewAccount(
            person_key=self.child, kind="syndex", label="Lab", config={"url": "https://hub.test/mcp"},
            secret="fixture",
        ))
        return self

    async def __aexit__(self, *_):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM memories WHERE person = ANY(CAST(:keys AS text[]))"
            ), {"keys": [self.adult, self.child]})
            if self.turns:
                await connection.execute(text("DELETE FROM turns WHERE turn_id = ANY(:turns)"),
                                         {"turns": self.turns})
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"
            ), {"keys": [self.adult, self.child]})
        await self.engine.dispose()

    async def record(self, key, *, outcome="ok", source="console"):
        turn_id = uuid4()
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
                VALUES (:turn_id, :source, :outcome, 12, (SELECT min(id) FROM config_revisions),
                    '[]'::jsonb, CAST(:messages AS json))
            """), {"turn_id": turn_id, "source": source, "outcome": outcome,
                   "messages": '{"input": "Overview fixture", "output": "Fixture reply"}'})
        self.turns.append(turn_id)


@requires_database
def test_the_operations_page_counts_the_days_turns():
    async def exercise():
        async with Console() as console:
            async with signed_in(console.app, username=console.usernames[0], role="admin") as api:
                first = await api.get(WORKBENCH + "/overview")
                assert first.status_code == 200, first.text
                before = first.json()
                await console.record(console.adult)
                await console.record(console.adult, outcome="model_error")
                after = (await api.get(WORKBENCH + "/overview")).json()

                assert after["today"]["turns"] == before["today"]["turns"] + 2
                assert after["today"]["failed"] == before["today"]["failed"] + 1
                assert after["today"]["by_source"]["chat"] == before["today"]["by_source"]["chat"] + 2
                assert [row["hour"] for row in after["hourly"]] == list(range(24))
                assert len(after["last_7d"]) == 7
                assert after["household"]["people"] >= 2
                assert after["household"]["satellites"] == []
                assert after["now"]["in_flight"] == 0
                assert after["now"]["llm_slots"] == [
                    {"backend": "primary", "used": 0, "max": 1},
                ]
    asyncio.run(exercise())


@requires_database
def test_the_home_page_serves_the_persons_own_setup():
    async def exercise():
        async with Console() as console:
            async with signed_in(console.app, username=console.usernames[0]) as api:
                response = await api.get(ME + "/overview")
                assert response.status_code == 200, response.text
                body = response.json()

                assert body["greeting"]["name"] == "Overview adult"
                assert body["greeting"]["timezone"] == "Europe/Copenhagen"
                assert body["greeting"]["part_of_day"] in {"morning", "afternoon", "evening", "night"}
                assert body["today"]["pending_suggestions"] >= 1
                assert body["today"]["active_watches"] == 0
                assert body["today"]["packages_on_way"] == 0
                assert body["today"]["next_event"] is None
                assert body["assistant"]["id"] == "biflok"
                assert body["assistant"]["name"]
                assert body["memory"]["facts"] >= 0 and body["memory"]["preferences"] >= 0
                assert body["accounts"] == []
                assert body["weather"] is None
                assert body["lab"] is None
                assert body["fun_fact"] is None
    asyncio.run(exercise())


@requires_database
def test_the_home_page_counts_a_watch_created_through_the_new_store():
    async def exercise():
        async with Console() as console:
            store = WatchStore(console.engine)
            watch = await store.create(NewWatch(
                person_key=console.adult, title="Overview watch",
                instruction="Check the release page",
            ))
            async with console.engine.connect() as connection:
                assert await connection.scalar(text("""
                    SELECT count(*) FROM watches WHERE person_key = :key AND title = :title
                """), {"key": console.adult, "title": watch.title}) == 0
            async with signed_in(console.app, username=console.usernames[0]) as api:
                response = await api.get(ME + "/overview")
                assert response.status_code == 200, response.text
                body = response.json()
                assert body["today"]["active_watches"] == 1
    asyncio.run(exercise())


@requires_database
def test_a_personal_block_that_raises_is_a_gap(monkeypatch):
    async def broken(state, key):
        raise RuntimeError("the memory store is broken")

    monkeypatch.setattr(overview, "memory_block", broken)

    async def exercise():
        async with Console() as console:
            async with signed_in(console.app, username=console.usernames[0]) as api:
                response = await api.get(ME + "/overview")
                assert response.status_code == 200, response.text
                body = response.json()
                assert body["memory"] is None
                assert body["greeting"]["name"] == "Overview adult"
                assert body["today"]["pending_suggestions"] >= 1
    asyncio.run(exercise())


@requires_database
def test_the_homelab_block_is_absent_for_a_child_and_for_a_stranger():
    async def exercise():
        async with Console() as console:
            async with signed_in(console.app, username=console.usernames[1]) as api:
                child = await api.get(ME + "/overview")
                assert child.status_code == 200, child.text
                # The child has a hub connected; a homelab is an adult's own infrastructure.
                assert child.json()["lab"] is None
                # An account is shown by kind, label and its last test, and by nothing else.
                assert child.json()["accounts"] == [{"kind": "syndex", "label": "Lab", "ok": None}]
            async with signed_in(console.app, username=console.usernames[2]) as api:
                stranger = await api.get(ME + "/overview")
                assert stranger.status_code == 404
    asyncio.run(exercise())
