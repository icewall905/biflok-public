"""Location sharing: settings, the stored point, Find my, Home Assistant and the assistant's line."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, locations, person_context
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.identity import Principal
from biflok.settings_store import SecretBox

ME = "/admin/api/me"
API_KEY = "locations-fixture-key"
HOME = locations.Home(48.8561, 2.3483, 100.0)
requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)


def now():
    return datetime.now(timezone.utc)


def point(minutes_ago=0, **extra):
    return {"lat": 48.8562, "lon": 2.3484, "accuracy_m": 12, "battery_pct": 81,
            "recorded_at": (now() - timedelta(minutes=minutes_ago)).isoformat(), **extra}


def settings(sharing=True, share_assistant=False, share_ha=False, viewers=()):
    return {"sharing": sharing, "share_assistant": share_assistant, "share_ha": share_ha,
            "viewers": list(viewers)}


class House:
    """Three linked people (Ava, Bo, Cy) over the disposable database; home is known."""

    def __init__(self, home=HOME):
        self.engine = create_async_engine(database_url())
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key=API_KEY, primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.app.state.secret_box = SecretBox(None)
        # Never ask a real Home Assistant: the cached home is what the routes read.
        self.app.state.location_home = (home, time.monotonic() + 3600)
        suffix = uuid4().hex[:8]
        self.names = ["Ava", "Bo", "Cy"]
        self.people = [f"loc-{name.lower()}-{suffix}" for name in self.names]
        self.usernames = [f"loc-account-{name.lower()}-{suffix}" for name in self.names]

    async def __aenter__(self):
        async with self.engine.begin() as connection:
            for key, name, username in zip(self.people, self.names, self.usernames):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone, language)
                    VALUES (:key, :name, 'adult', 'Europe/Copenhagen', 'da')
                """), {"key": key, "name": name})
                await connection.execute(text("""
                    INSERT INTO person_identities (person_key, kind, value, trust)
                    VALUES (:key, 'console_user', :username, 'verified')
                """), {"key": key, "username": username})
        return self

    async def __aexit__(self, *_):
        async with self.engine.begin() as connection:
            # Settings, shares and points go with the people, through ON DELETE CASCADE.
            await connection.execute(text("DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                                     {"keys": self.people})
        await self.engine.dispose()

    @asynccontextmanager
    async def signed_in(self, index=0, role="viewer", username=None):
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": self.usernames[index] if username is None else username, "role": role,
        }
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://console.test") as api:
            yield api

    @asynccontextmanager
    async def home_assistant(self, key=API_KEY):
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://api.test", headers=headers) as api:
            yield api

    async def stored(self, key):
        async with self.engine.connect() as connection:
            return await connection.scalar(text("SELECT count(*) FROM person_locations WHERE person_key = :key"),
                                           {"key": key})


@requires_database
def test_settings_round_trip_and_defaults():
    async def exercise():
        async with House() as house:
            ava, bo, cy = house.people
            async with house.signed_in(0) as api:
                first = await api.get(f"{ME}/location")
                assert first.status_code == 200, first.text
                body = first.json()
                assert body["settings"] == settings(sharing=False)
                assert body["last"] is None
                assert body["home"] == {"lat": 48.8561, "lon": 2.3483, "radius_m": 100.0}
                mine = [person for person in body["people"] if person["key"] in house.people]
                assert mine == [{"key": bo, "name": "Bo"}, {"key": cy, "name": "Cy"}]

                saved = await api.put(f"{ME}/location/settings",
                                      json=settings(True, True, False, [cy, bo, cy]))
                assert saved.status_code == 200, saved.text
                assert saved.json()["settings"] == settings(True, True, False, sorted([bo, cy]))
                again = await api.get(f"{ME}/location")
                assert again.json()["settings"] == saved.json()["settings"]

                fewer = await api.put(f"{ME}/location/settings", json=settings(True, False, True, [bo]))
                assert fewer.json()["settings"] == settings(True, False, True, [bo])

                # Unknown keys, oneself, a missing field, too many viewers and extra fields are refused.
                for bad in (settings(viewers=["nobody-here"]), settings(viewers=[ava]),
                            {"sharing": True, "share_assistant": False, "share_ha": False},
                            settings(viewers=[f"p{n}" for n in range(33)]),
                            {**settings(), "person": bo}):
                    refused = await api.put(f"{ME}/location/settings", json=bad)
                    assert refused.status_code == 422, (bad, refused.text)
                assert (await api.get(f"{ME}/location")).json()["settings"] == settings(True, False, True, [bo])

            # No ?person= override, even for an administrator.
            async with house.signed_in(0, role="admin") as api:
                theirs = await api.get(f"{ME}/location", params={"person": bo})
                assert theirs.json()["settings"] == settings(True, False, True, [bo])
            async with house.signed_in(username="loc-nobody-" + uuid4().hex[:6]) as api:
                assert (await api.get(f"{ME}/location")).status_code == 404
                assert (await api.get(f"{ME}/find")).status_code == 404

    asyncio.run(exercise())


@requires_database
def test_points_need_sharing_keep_the_newest_and_refuse_the_future():
    async def exercise():
        async with House() as house:
            ava = house.people[0]
            async with house.signed_in(0) as api:
                off = await api.post(f"{ME}/location", json=point())
                assert off.status_code == 409
                assert off.json() == {"detail": "Location sharing is off."}
                assert await house.stored(ava) == 0

                await api.put(f"{ME}/location/settings", json=settings())
                fresh = await api.post(f"{ME}/location", json=point(minutes_ago=1, altitude_m=2.28))
                assert fresh.status_code == 202, fresh.text
                assert fresh.json() == {"stored": True}
                stale = await api.post(f"{ME}/location", json={**point(minutes_ago=10), "lat": 10.0})
                assert stale.status_code == 202
                assert stale.json() == {"stored": False}
                last = (await api.get(f"{ME}/location")).json()["last"]
                assert last["lat"] == 48.8562 and last["altitude_m"] == pytest.approx(2.28) and last["speed_mps"] is None
                assert last["battery_pct"] == 81 and last["recorded_at"].endswith("Z")
                assert last["received_at"]

                future = (now() + timedelta(minutes=6)).isoformat()
                ahead = await api.post(f"{ME}/location", json={**point(), "recorded_at": future})
                assert ahead.status_code == 422
                soon = (now() + timedelta(minutes=2)).isoformat()
                assert (await api.post(f"{ME}/location", json={**point(), "recorded_at": soon})).json() == {
                    "stored": True}
                for bad in ({**point(), "lat": 91}, {**point(), "lon": -181}, {**point(), "battery_pct": 101},
                            {**point(), "speed_mps": -1}, {**point(), "accuracy_m": 100001},
                            {**point(), "recorded_at": "2026-12-18T10:00:00"}, {"lat": 1, "lon": 1},
                            {**point(), "extra": 1}):
                    assert (await api.post(f"{ME}/location", json=bad)).status_code == 422, bad

                deleted = await api.delete(f"{ME}/location")
                assert deleted.status_code == 204
                assert await house.stored(ava) == 0

                await api.post(f"{ME}/location", json=point())
                assert await house.stored(ava) == 1
                await api.put(f"{ME}/location/settings", json=settings(sharing=False))
                assert await house.stored(ava) == 0
                assert (await api.get(f"{ME}/location")).json()["last"] is None

    asyncio.run(exercise())


@requires_database
def test_find_shows_oneself_first_then_only_those_who_share_with_you():
    async def exercise():
        async with House() as house:
            ava, bo, cy = house.people
            # Ava shares with Bo, Bo shares with nobody, Cy shares with Bo and Ava, far from home.
            async with house.signed_in(0) as api:
                await api.put(f"{ME}/location/settings", json=settings(viewers=[bo]))
                await api.post(f"{ME}/location", json=point())
            async with house.signed_in(1) as api:
                await api.put(f"{ME}/location/settings", json=settings())
                await api.post(f"{ME}/location", json=point())
            async with house.signed_in(2) as api:
                await api.put(f"{ME}/location/settings", json=settings(viewers=[ava, bo]))
                await api.post(f"{ME}/location", json={**point(), "lat": 48.88, "accuracy_m": 5000})

            async with house.signed_in(1) as api:
                found = (await api.get(f"{ME}/find")).json()
            ours = [person for person in found["people"] if person["key"] in house.people]
            assert [person["key"] for person in ours] == [bo, ava, cy]
            assert [person["self"] for person in ours] == [True, False, False]
            assert ours[1]["at_home"] is True and ours[1]["distance_home_m"] < 100
            assert ours[2]["at_home"] is False and ours[2]["distance_home_m"] > 2000
            assert set(ours[0]) == {"key", "name", "self", "lat", "lon", "accuracy_m", "battery_pct",
                                    "recorded_at", "at_home", "distance_home_m"}
            assert found["home"] == HOME.as_json()

            # Ava sees herself and Cy; an admin sees no more than their own viewer list allows.
            async with house.signed_in(0, role="admin") as api:
                found = (await api.get(f"{ME}/find", params={"person": bo})).json()
            assert [person["key"] for person in found["people"] if person["key"] in house.people] == [ava, cy]

            # Cy stops sharing: gone from everyone's page, and the point is deleted.
            async with house.signed_in(2) as api:
                await api.put(f"{ME}/location/settings", json=settings(sharing=False, viewers=[ava, bo]))
                mine = (await api.get(f"{ME}/find")).json()
            assert [person for person in mine["people"] if person["key"] in house.people] == []
            async with house.signed_in(1) as api:
                found = (await api.get(f"{ME}/find")).json()
            assert [person["key"] for person in found["people"] if person["key"] in house.people] == [bo, ava]

    asyncio.run(exercise())


@requires_database
def test_find_without_home_leaves_home_fields_null():
    async def exercise():
        async with House(home=None) as house:
            async with house.signed_in(0) as api:
                await api.put(f"{ME}/location/settings", json=settings())
                await api.post(f"{ME}/location", json=point())
                found = (await api.get(f"{ME}/find")).json()
            assert found["home"] is None
            assert found["people"][0]["at_home"] is None and found["people"][0]["distance_home_m"] is None

    asyncio.run(exercise())


@requires_database
def test_home_assistant_needs_the_key_and_sees_only_share_ha():
    async def exercise():
        async with House() as house:
            ava = house.people[0]
            async with house.signed_in(0) as api:
                await api.put(f"{ME}/location/settings", json=settings(share_ha=True))
                await api.post(f"{ME}/location", json=point())
            async with house.signed_in(1) as api:
                await api.put(f"{ME}/location/settings", json=settings(share_ha=False, share_assistant=True))
                await api.post(f"{ME}/location", json=point())
            async with house.signed_in(2) as api:
                await api.put(f"{ME}/location/settings", json=settings(share_ha=True))  # no point yet

            for key in (None, "wrong-key"):
                async with house.home_assistant(key) as api:
                    assert (await api.get("/v1/locations")).status_code == 401
            async with house.home_assistant() as api:
                listed = await api.get("/v1/locations")
            assert listed.status_code == 200
            body = listed.json()
            assert body["version"] == 1
            ours = [person for person in body["people"] if person["key"] in house.people]
            assert [person["key"] for person in ours] == [ava]
            assert set(ours[0]) == {"key", "name", "lat", "lon", "accuracy_m", "altitude_m", "speed_mps",
                                    "battery_pct", "recorded_at"}
            assert ours[0]["name"] == "Ava" and ours[0]["altitude_m"] is None

    asyncio.run(exercise())


@requires_database
def test_the_assistant_line_needs_share_assistant():
    async def exercise():
        async with House() as house:
            ava = house.people[0]
            state = house.app.state
            async with house.signed_in(0) as api:
                await api.put(f"{ME}/location/settings", json=settings(share_assistant=False))
                await api.post(f"{ME}/location", json=point(minutes_ago=4))
                assert await locations.line_for(state, ava) is None
                await api.put(f"{ME}/location/settings", json=settings(share_assistant=True))
                line = await locations.line_for(state, ava)
                assert line.startswith("Location (shared by them): 48.8562, 2.3484 ±12 m, 4 min ago")
                assert line.endswith("— at home")

    asyncio.run(exercise())


# Without a database


def test_the_line_reads_accuracy_age_and_home():
    recorded = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    at = recorded + timedelta(minutes=4)
    near = {"lat": 48.8561, "lon": 2.3483, "accuracy_m": 12, "recorded_at": recorded}
    assert locations.assistant_line(near, HOME, at) == (
        "Location (shared by them): 48.8561, 2.3483 ±12 m, 4 min ago — at home")
    far = {**near, "lat": 48.8768, "accuracy_m": None}
    line = locations.assistant_line(far, HOME, recorded + timedelta(hours=30))
    assert line == "Location (shared by them): 48.8768, 2.3483, 30 h ago — 2.3 km from home"
    assert locations.assistant_line(near, None, recorded + timedelta(days=3)).endswith(", 3 days ago")
    edge = {**near, "lat": 48.8561 + 0.0016, "accuracy_m": 90}  # ~178 m out of a 100 m zone
    assert locations.relative_to_home(edge, HOME)[0] is True
    assert locations.relative_to_home({**edge, "accuracy_m": 50}, HOME)[0] is False
    vague = {**near, "lat": 48.8561 + 0.0025, "accuracy_m": 5000}  # ~278 m out: accuracy counts 100 m at most
    assert locations.relative_to_home(vague, HOME) == (False, 278)


def test_zone_home_is_parsed_strictly():
    good = {"attributes": {"latitude": 48.78, "longitude": 2.28, "radius": 150}}
    assert locations.parsed_home(good) == locations.Home(48.78, 2.28, 150.0)
    for bad in (None, [], {}, {"attributes": {"latitude": "x", "longitude": 1}},
                {"attributes": {"latitude": 95, "longitude": 1}},
                {"attributes": {"latitude": float("nan"), "longitude": 1}}):
        assert locations.parsed_home(bad) is None


def test_home_is_cached_and_a_failure_is_none():
    async def exercise():
        state = SimpleNamespace(db=None)
        with patch.object(locations, "read_home", AsyncMock(side_effect=RuntimeError("down"))) as broken:
            assert await locations.home(state) is None
            assert await locations.home(state) is None
        assert broken.await_count == 1
        state.location_home = None
        with patch.object(locations, "read_home", AsyncMock(return_value=HOME)) as working:
            assert await locations.home(state) == HOME
            assert await locations.home(state) == HOME
        assert working.await_count == 1
        assert state.location_home[1] - time.monotonic() > 500
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={
            "entity_id": "zone.home", "attributes": {"latitude": 1.5, "longitude": 2.5, "radius": 50}}))
        connection = SimpleNamespace(url="http://ha.test", token=None, verify_tls=True)
        with patch.object(locations.lists, "read_connection", AsyncMock(return_value=connection)):
            assert await locations.read_home(state, transport=transport) == locations.Home(1.5, 2.5, 50.0)

    asyncio.run(exercise())


class FakeRules:
    def __init__(self, engine):
        pass

    async def list(self, *args, **kwargs):
        return []


def test_the_person_block_carries_the_line_only_on_a_trusted_personal_channel():
    async def exercise():
        state = SimpleNamespace(db=object())
        person = {"display_name": "Ava"}
        line = "Location (shared by them): 48.8561, 2.3483 ±12 m, 4 min ago — at home"
        with patch.object(person_context, "RuleStore", FakeRules), \
                patch.object(person_context.locations, "line_for", AsyncMock(return_value=line)) as lookup:
            for trust in ("verified", "recognized"):
                block = await person_context.block(state, Principal("ava", trust, "speaker_id"), "hi", person)
                assert line in block.text and "Ava is the person you are answering." in block.text
            for principal in (Principal("ava", "verified", "speaker_id", shared=True),
                              Principal("ava", "probable", "speaker_id"),
                              Principal("ava", "household", "speaker_id"),
                              Principal("ava", "unknown", "speaker_id")):
                assert (await person_context.block(state, principal, "hi", person)).text == ""
            assert lookup.await_count == 2
            lookup.return_value = None
            assert (await person_context.block(state, Principal("ava", "verified", "speaker_id"),
                                               "hi", person)).text == ""

    asyncio.run(exercise())


def test_the_console_policy_lets_the_find_my_map_load_openstreetmap_tiles():
    async def exercise():
        app = create_app()
        app.state.settings = Settings(api_key=API_KEY, primary=Backend(url="http://model.test/v1", model="fixture"))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api.test") as api:
            response = await api.get("/v1/locations")
        assert response.status_code == 401
        policy = [part.strip() for part in response.headers["Content-Security-Policy"].split(";")]
        assert "img-src 'self' https://tile.openstreetmap.org" in policy
        assert policy == ["default-src 'self'", "style-src 'self' 'unsafe-inline'",
                          "img-src 'self' https://tile.openstreetmap.org",
                          "frame-src https://www.youtube-nocookie.com", "frame-ancestors 'none'",
                          "form-action 'self'"]

    asyncio.run(exercise())
