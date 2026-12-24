"""House events against a real database: intake, restarts, rules, messages and erasing.

Uses a database of its own on the disposable server in ``BIFLOK_FRESH_INSTALL_URL``.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import uuid

from fastapi import FastAPI
from pydantic import SecretStr
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from biflok import auth
from biflok.hive.automations import AutomationStore
from biflok.hive.bees import seed_bees
from biflok.hive.context import CallContext
from biflok.house import api, events, messages, patterns, settings, triggers

OFFERED = "BIFLOK_FRESH_INSTALL_URL"
pytestmark = pytest.mark.skipif(os.getenv(OFFERED) is None, reason=f"set {OFFERED} to a disposable PostgreSQL server")
DOOR = "binary_sensor.main_door_sensor_opening"
KEY = "fixture-bridge-key"
SESSION = "a" * 32
OWNER = "house-owner"


async def admin(url, statement):
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.execute(text(statement))
    await engine.dispose()


def alembic(url, name, *arguments):
    done = subprocess.run([sys.executable, "-m", "alembic", *arguments], cwd=Path(__file__).parents[1], env={
        "PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "POSTGRES_USER": url.username,
        "POSTGRES_PASSWORD": url.password, "BIFLOK_DB_HOST": url.host, "POSTGRES_DB": name,
    }, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr


@pytest.fixture(scope="module")
def database():
    url = make_url(os.environ[OFFERED]).set(drivername="postgresql+asyncpg")
    name = f"bf_house_{uuid.uuid4().hex[:12]}"
    asyncio.run(admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    try:
        alembic(url, name, "upgrade", "head")
        engine = create_async_engine(url.set(database=name), poolclass=NullPool)
        asyncio.run(seed_bees(engine))
        yield engine
    finally:
        asyncio.run(admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def run(awaitable):
    return asyncio.run(awaitable)


async def sql(engine, statement, **values):
    async with engine.begin() as connection:
        result = await connection.execute(text(statement), values)
        return [dict(row) for row in result.mappings()] if result.returns_rows else None


@pytest.fixture(autouse=True)
def clean(database):
    async def prepare():
        for table in ("jobs", "house_messages", "house_trigger_state", "automations", "house_events", "house_batches",
                      "house_gaps", "house_state", "house_patterns"):
            await sql(database, f"DELETE FROM {table}")
        await sql(database, "DELETE FROM settings WHERE key IN ('home_assistant', 'hive')")
        await sql(database, """INSERT INTO people (key, display_name, kind, timezone)
                  VALUES (:key, 'Owner', 'adult', 'Europe/Copenhagen') ON CONFLICT DO NOTHING""", key=OWNER)
        await sql(database, """INSERT INTO local_users (username, password_hash, role)
                  VALUES ('house-admin', 'x', 'admin') ON CONFLICT (username) DO UPDATE SET role = 'admin'""")
        await sql(database, """INSERT INTO person_identities (person_key, kind, value, trust)
                  VALUES (:key, 'console_user', 'house-admin', 'verified') ON CONFLICT DO NOTHING""", key=OWNER)
        await settings.save(database, "test", settings.HouseSettings(enabled=True))
    run(prepare())


def now():
    return datetime.now(timezone.utc)


def batch(seq, *changes, session=SESSION, dropped=0, states=None):
    return events.Batch(type="events", bridge_id="home-1", session=session, seq=seq, dropped=dropped, events=[
        {"entity_id": entity, "old": old, "new": new, "at": at, "cause": cause}
        for entity, old, new, at, cause in changes], states=states or {})


async def make_rule(engine, title="Door left open", **trigger):
    row, _ = await AutomationStore(engine).create({
        "slug": f"house-{uuid.uuid4().hex[:8]}", "person_key": OWNER, "title": title, "bee_id": "sentinel",
        "instruction": "Say that the door is open.",
        "trigger": {"type": "ha_state", "entity_id": DOOR, "to": "on", "message": "The {name} is open.", **trigger},
    }, context=CallContext(person_key=OWNER, is_admin=True, engine=engine))
    return row["id"]


async def outcomes(engine):
    return [row["outcome"] for row in await sql(engine, "SELECT outcome FROM house_messages ORDER BY id")]


def test_a_batch_sent_twice_is_stored_once_and_a_new_session_starts_over(database):
    first = batch(1, (DOOR, "off", "on", now(), "device"))
    assert run(events.store(database, first)) == 1
    assert run(events.store(database, first)) == 0
    assert run(events.store(database, batch(1, (DOOR, "on", "off", now(), "device"), session="b" * 32))) == 1
    assert len(run(sql(database, "SELECT id FROM house_events"))) == 2


def test_two_copies_at_once_are_stored_once(database):
    copy = batch(1, (DOOR, "off", "on", now(), "device"))

    async def both():
        return await asyncio.gather(events.store(database, copy), events.store(database, copy))
    assert sorted(run(both())) == [0, 1]


def test_current_states_are_not_events_and_keep_since(database):
    opened = now() - timedelta(hours=2)
    run(events.store(database, batch(1, states={DOOR: {"state": "on", "since": opened}})))
    run(events.store(database, batch(2, states={DOOR: {"state": "unavailable", "since": now()}})))
    run(events.store(database, batch(3, states={DOOR: {"state": "on", "since": now()}})))
    assert run(sql(database, "SELECT state, known_state, since FROM house_state")) == [
        {"state": "on", "known_state": "on", "since": opened}]
    assert run(sql(database, "SELECT id FROM house_events")) == []


def test_dropped_events_leave_a_gap(database):
    run(events.store(database, batch(1, dropped=7)))
    assert run(sql(database, "SELECT dropped FROM house_gaps")) == [{"dropped": 7}]


def test_a_new_rule_only_records_until_it_is_switched_on(database):
    async def story():
        rule = await make_rule(database, cooldown_seconds=60)
        await events.store(database, batch(1, (DOOR, "off", "on", now(), "device")))
        assert await triggers.run_once(database) == 1
        assert await triggers.run_once(database) == 0
        assert await messages.settle(database) == {"shadow": 1}
        assert await sql(database, "SELECT message FROM jobs") == []
        assert await messages.set_live(database, rule, True, "house-admin")
        await sql(database, "UPDATE house_trigger_state SET last_fired_at = NULL")
        await events.store(database, batch(2, (DOOR, "on", "off", now(), "device"),
                                           (DOOR, "off", "on", now(), "device")))
        await triggers.run_once(database)
        assert await messages.settle(database) == {"sent": 1}
        assert await messages.settle(database) == {}
        assert await sql(database, "SELECT message, bee_id, kind FROM jobs") == [
            {"message": "The main door is open.", "bee_id": "sentinel", "kind": "intention"}]
        # Somebody changes what it watches: the approval was for the old trigger.
        await sql(database, """UPDATE automations SET trigger = jsonb_set(trigger, '{message}', '"Other"')""")
        await sql(database, "UPDATE house_trigger_state SET last_fired_at = NULL")
        await events.store(database, batch(3, (DOOR, "on", "off", now(), "device"),
                                           (DOOR, "off", "on", now(), "device")))
        await triggers.run_once(database)
        assert await messages.settle(database) == {"shadow": 1}
    run(story())


def test_a_wait_survives_a_restart_and_two_workers_fire_once(database):
    async def story():
        await make_rule(database, for_seconds=600)
        opened = now()
        await events.store(database, batch(1, (DOOR, "off", "on", opened, "device")))
        assert await triggers.run_once(database, now=opened + timedelta(seconds=5)) == 0
        late = opened + timedelta(seconds=601)
        assert sum(await asyncio.gather(*(triggers.run_once(database, now=late) for _ in range(4)))) == 1
        assert await sql(database, "SELECT held_seconds FROM house_messages") == [{"held_seconds": 601}]
    run(story())


def test_an_edited_rule_forgets_its_wait_but_a_new_message_does_not(database):
    async def story():
        await make_rule(database, for_seconds=600)
        opened = now()
        await events.store(database, batch(1, (DOOR, "off", "on", opened, "device")))
        await triggers.run_once(database, now=opened)
        await sql(database, """UPDATE automations SET trigger = jsonb_set(trigger, '{message}', '"Other"')""")
        assert await triggers.run_once(database, now=opened + timedelta(seconds=601)) == 1

        await sql(database, "UPDATE house_trigger_state SET last_fired_at = NULL")
        await events.store(database, batch(2, (DOOR, "on", "off", opened, "device"),
                                           (DOOR, "off", "on", opened, "device")))
        await triggers.run_once(database, now=opened)
        await sql(database, "UPDATE automations SET trigger = jsonb_set(trigger, '{for_seconds}', '3600')")
        assert await triggers.run_once(database, now=opened + timedelta(seconds=601)) == 0
        assert await triggers.run_once(database, now=opened + timedelta(seconds=3601)) == 0
    run(story())


def test_a_blocked_entity_can_be_read(database):
    """The blocklist stops control. A rule only watches, so the lock's own state may start it."""
    async def story():
        await sql(database, """
            INSERT INTO settings (key, value, updated_by) VALUES ('home_assistant', CAST(:value AS jsonb), 'test')
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """, value=json.dumps({"control": {"blocklist": [DOOR]}}))
        await make_rule(database)
        await events.store(database, batch(1, (DOOR, "off", "on", now(), "device")))
        assert await triggers.run_once(database) == 1
        await sql(database, "DELETE FROM settings WHERE key = 'home_assistant'")
    run(story())


def test_people_who_are_not_administrators_start_nothing(database):
    async def story():
        await make_rule(database)
        await sql(database, "UPDATE local_users SET role = 'viewer' WHERE username = 'house-admin'")
        await events.store(database, batch(1, (DOOR, "off", "on", now(), "device")))
        assert await triggers.run_once(database) == 0
        assert await sql(database, "SELECT id FROM house_events WHERE NOT handled") == []
    run(story())


def test_the_same_door_is_one_message_and_the_day_has_a_limit(database):
    async def story():
        await settings.save(database, "test", settings.HouseSettings(enabled=True, daily_messages=2))
        rules = [await make_rule(database, title=str(index), entity_id=entity)
                 for index, entity in enumerate([DOOR, DOOR, "binary_sensor.b", "binary_sensor.c"])]
        for rule in rules:
            await messages.set_live(database, rule, True, "house-admin")
        await events.store(database, batch(1, *((entity, "off", "on", now(), "device") for entity in
                                                (DOOR, "binary_sensor.b", "binary_sensor.c"))))
        assert await triggers.run_once(database) == 4
        assert await messages.settle(database) == {"sent": 2, "merged": 1, "limited": 1}
    run(story())


def test_three_unhelpful_messages_in_a_row_switch_a_rule_off(database):
    async def story():
        rule = await make_rule(database)
        await messages.set_live(database, rule, True, "house-admin")
        for _ in range(3):
            await sql(database, """INSERT INTO house_messages (automation_id, person_key, entity_id, state, outcome,
                      fired_at) VALUES (:rule, :person, :door, 'on', 'sent', now())""",
                      rule=rule, person=OWNER, door=DOOR)
        ids = [row["id"] for row in await sql(database, "SELECT id FROM house_messages ORDER BY id")]
        assert [(await messages.mark(database, item, False))["switched_off"] for item in ids] == [False, False, True]
        assert await sql(database, "SELECT live_trigger FROM house_trigger_state") == [{"live_trigger": None}]
        assert await messages.mark(database, 999_999_999, True) is None
    run(story())


def test_a_rule_without_a_message_goes_to_the_bee_and_is_offered_again_after_a_crash(database):
    class Dispatcher:
        def __init__(self):
            self.runs, self.evidence = [], []

        def attach_evidence(self, automation_id, evidence):
            self.evidence.append(evidence)

        def submit_automation(self, automation_id, *, trigger_kind):
            self.runs.append((automation_id, trigger_kind))

        def pump(self):
            pass

    async def story():
        rule = await make_rule(database, message=None)
        await messages.set_live(database, rule, True, "house-admin")
        await events.store(database, batch(1, (DOOR, "off", "on", now(), "device")))
        await triggers.run_once(database)
        assert await messages.settle(database, None) == {}
        assert await outcomes(database) == ["pending"]
        dispatcher = Dispatcher()
        assert await messages.settle(database, dispatcher) == {"run": 1}
        assert dispatcher.runs == [(rule, "ha_state")] and dispatcher.evidence[0]["kind"] == "ha_state"
        assert await messages.recover(database) == 1
        assert await messages.settle(database, dispatcher) == {"run": 1}
        await sql(database, """INSERT INTO automation_runs (automation_id, automation_rev, bee_id, bee_rev,
                  trigger_kind, outcome, started_at) VALUES (:rule, 1, 'sentinel', 1, 'ha_state', 'success',
                  now() + interval '1 second')""", rule=rule)
        assert await messages.recover(database) == 0
    run(story())


def test_history_is_pruned_and_can_be_erased_for_one_entity(database):
    async def story():
        old = now() - timedelta(days=61)
        await events.store(database, batch(1, (DOOR, "off", "on", old, "device"),
                                           ("light.a", "off", "on", now(), "user"), (DOOR, "on", "off", now(), "user")))
        assert await events.prune(database) == 1
        assert await events.erase(database, DOOR) == 1
        assert [row["entity_id"] for row in await sql(database, "SELECT entity_id FROM house_state")] == ["light.a"]
        assert await events.erase(database) == 1
        assert await sql(database, "SELECT entity_id FROM house_state") == []
    run(story())


def test_routines_ignore_automations_gaps_and_people(database):
    async def story():
        moment = datetime(2026, 12, 1, 3, tzinfo=timezone.utc)
        changes = []
        for back in range(29, 0, -1):
            evening = (moment - timedelta(days=back)).replace(hour=20, minute=30)
            for entity, cause in (("light.by_hand", "user"), ("light.by_rule", "automation"), ("person.one", "device")):
                changes.append((entity, "on", "off", evening, cause))
        await events.store(database, batch(1, *changes))
        assert await patterns.refresh(database, "Europe/Copenhagen", now=moment) == 2
        found = await sql(database, "SELECT id, detail FROM house_patterns")
        assert {row["detail"]["entity"] for row in found} == {"light.by_hand"}
        await sql(database, "UPDATE house_patterns SET answer = 'never', answered_at = :at", at=moment)
        await patterns.refresh(database, "Europe/Copenhagen", now=moment + timedelta(days=40))
        await patterns.refresh(database, "Europe/Copenhagen", now=moment)
        assert {row["answer"] for row in await sql(database, "SELECT answer FROM house_patterns")} == {"never"}
    run(story())


@pytest.fixture
def client(database):
    app = FastAPI()
    app.state.db = database
    app.state.settings = SimpleNamespace(api_key=SecretStr(KEY))
    app.include_router(events.router)
    app.include_router(api.router)
    app.dependency_overrides[auth.require_admin] = lambda: {"username": "house-admin", "role": "admin"}
    with TestClient(app) as test_client:
        yield test_client


def message(seq=1):
    return batch(seq, (DOOR, "off", "on", now(), "device")).model_dump_json()


def test_the_socket_acknowledges_what_it_stored(client, database):
    with client.websocket_connect("/v1/bridge/events", headers={"Authorization": f"Bearer {KEY}"}) as socket:
        socket.send_text(message())
        assert socket.receive_json() == {"type": "ack", "seq": 1}
        socket.send_text('{"type": "snapshot"}')
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert closed.value.code == 1008
    assert len(run(sql(database, "SELECT id FROM house_events"))) == 1


def test_the_socket_refuses_a_wrong_key_and_a_house_that_is_off(client, database):
    def code(key):
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("/v1/bridge/events", headers={"Authorization": f"Bearer {key}"}):
                pass
        return closed.value.code
    assert code("wrong") == 1008
    with client.websocket_connect("/v1/bridge/events", headers={"Authorization": f"Bearer {KEY}"}) as socket:
        run(settings.save(database, "test", settings.HouseSettings()))
        socket.send_text(message())
        with pytest.raises(WebSocketDisconnect):
            socket.receive_json()
    assert code(KEY) == 1013
    assert run(sql(database, "SELECT id FROM house_events")) == []


def test_the_console_routes(client, database):
    rule = run(make_rule(database, for_seconds=60))
    run(events.store(database, batch(1, (DOOR, "off", "on", now() - timedelta(minutes=10), "device"))))
    run(triggers.run_once(database))
    run(messages.settle(database))
    base = "/admin/api/house"
    seen = client.get(base).json()
    assert seen["events"] == 1 and seen["waiting"] == 0 and seen["settings"]["enabled"] is True
    assert client.get(f"{base}/events", params={"cause": "user"}).json()["events"] == []
    assert client.get(f"{base}/events").json()["events"][0]["entity_id"] == DOOR
    assert client.get(f"{base}/entities").json()["entities"][0]["state"] == "on"
    listed = client.get(f"{base}/rules").json()["rules"][0]
    assert (listed["id"], listed["live"], listed["owner_is_admin"]) == (rule, False, True)
    assert client.put(f"{base}/rules/{rule}/live", json={"live": True}).status_code == 200
    assert client.get(f"{base}/rules").json()["rules"][0]["live"] is True
    assert client.put(f"{base}/rules/999999/live", json={"live": True}).status_code == 404
    tested = client.post(f"{base}/rules/test", json={"entity_id": DOOR, "to": "on", "for_seconds": 60,
                                                    "message": "{name}"}).json()
    assert tested["count"] == 1 and tested["firings"][0]["message"] == "main door"
    kept = client.get(f"{base}/messages").json()["messages"]
    assert [item["outcome"] for item in kept] == ["shadow"]
    assert client.put(f"{base}/messages/{kept[0]['id']}/helpful", json={"helpful": True}).status_code == 200
    assert client.post(f"{base}/patterns/refresh").json() == {"found": 0}
    assert client.get(f"{base}/patterns").json()["patterns"] == []
    assert client.put(f"{base}/patterns/1/answer", json={"answer": "agree"}).status_code == 404
    assert client.put(f"{base}/settings", json={"enabled": True, "retention_days": 1}).status_code == 422
    assert client.delete(f"{base}/events", params={"entity_id": DOOR}).json() == {"removed": 1}


def test_the_migration_goes_down_and_up_again(database):
    run(make_rule(database))
    alembic(database.url, database.url.database, "downgrade", "0081_bee_matrix")
    assert run(sql(database, "SELECT status, trigger FROM automations")) == [
        {"status": "paused", "trigger": {"type": "manual"}}]
    alembic(database.url, database.url.database, "upgrade", "head")
