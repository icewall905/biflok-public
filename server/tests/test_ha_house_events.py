"""The Home Assistant side of house events, with Home Assistant and aiohttp stood in for."""

import asyncio
from datetime import datetime, timezone
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from biflok.house.events import Batch

SOURCE = Path(__file__).parents[2] / "ha-integration" / "custom_components" / "biflok"
DOOR = "binary_sensor.door"
WHEN = datetime(2026, 12, 1, tzinfo=timezone.utc)
TEXT, CLOSE = "text", "close"


class ClientError(Exception):
    pass


@pytest.fixture
def integration(monkeypatch):
    """The integration's own modules, imported without its ``__init__`` or Home Assistant."""
    def fake(name, **values):
        module = ModuleType(name)
        module.__dict__.update(values)
        monkeypatch.setitem(sys.modules, name, module)

    class BiflokError(Exception):
        pass

    class BiflokNotFoundError(BiflokError):
        pass

    def track(hass, entities, action):
        hass.listeners["state_changed"] = action
        return lambda: hass.listeners.pop("state_changed")

    fake("aiohttp", ClientError=ClientError, WSMsgType=SimpleNamespace(TEXT=TEXT))
    fake("homeassistant")
    fake("homeassistant.core", HomeAssistant=object, callback=lambda function: function)
    fake("homeassistant.helpers")
    fake("homeassistant.helpers.event", async_track_state_change_event=track)
    fake("ha_biflok", __path__=[str(SOURCE)])
    fake("ha_biflok.bridge", entity_area=lambda hass, entity: "hall")
    fake("ha_biflok.client", BiflokClient=object, BiflokError=BiflokError, BiflokNotFoundError=BiflokNotFoundError)
    for name in ("outbox", "events"):
        monkeypatch.delitem(sys.modules, f"ha_biflok.{name}", raising=False)
    yield SimpleNamespace(outbox=importlib.import_module("ha_biflok.outbox"),
                          events=importlib.import_module("ha_biflok.events"), NotFound=BiflokNotFoundError,
                          Unavailable=BiflokError)
    for name in ("outbox", "events"):
        sys.modules.pop(f"ha_biflok.{name}", None)


def context(identity="c", parent=None, user=None):
    return SimpleNamespace(id=identity, parent_id=parent, user_id=user)


def state(value):
    return SimpleNamespace(state=value, last_changed=WHEN)


class Home:
    def __init__(self):
        self.listeners = {}
        self.current = {DOOR: state("off")}
        self.states = self
        self.bus = SimpleNamespace(async_listen=self.listen)

    def get(self, entity_id):
        return self.current.get(entity_id)

    def listen(self, kind, action):
        self.listeners[kind] = action
        return lambda: self.listeners.pop(kind)

    def change(self, new, cause=None):
        old, self.current[DOOR] = self.current[DOOR], state(new)
        self.listeners["state_changed"](SimpleNamespace(
            data={"entity_id": DOOR, "old_state": old, "new_state": self.current[DOOR]},
            context=cause or context(), time_fired=WHEN))


class Url:
    scheme = "https"

    def joinpath(self, *parts):
        return self

    def with_scheme(self, scheme):
        return self


class Server:
    """Takes batches; ``script`` says what to answer to each before answering normally."""

    not_found = None

    def __init__(self, script=(), offered=True):
        self.url, self.headers, self.session = Url(), {}, self
        self.script, self.offered = list(script), offered
        self.batches, self.connections, self.close_code = [], 0, None

    async def request(self, method, path):
        assert (method, path) == ("GET", "v1/bridge/events")
        if self.offered is None:
            raise self.not_found
        return {"wanted": self.offered}

    async def ws_connect(self, url, headers):
        self.connections += 1
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def send_json(self, batch):
        Batch.model_validate(batch)  # The server's own idea of a batch.
        self.batches.append({**batch})

    async def receive(self):
        answer = self.script.pop(0) if self.script else "ack"
        if answer == "ack":
            reply = {"type": "ack", "seq": self.batches[-1]["seq"]}
            return SimpleNamespace(type=TEXT, json=lambda: reply)
        self.close_code = answer
        return SimpleNamespace(type=CLOSE)


def play(integration, monkeypatch, server, story):
    real = asyncio.sleep
    waits = []

    async def quick(seconds):
        waits.append(seconds)
        await real(0)

    async def main():
        home = Home()
        task = asyncio.create_task(integration.events.run_events(home, server, "entry-1", (DOOR,)))
        async def settle():
            for _ in range(40):
                await real(0)
        try:
            await settle()
            await story(home, settle)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert home.listeners == {}

    monkeypatch.setattr(integration.events.asyncio, "sleep", quick)
    asyncio.run(main())
    return waits


def test_it_sends_what_is_so_and_then_what_changes(integration, monkeypatch):
    server = Server()

    async def story(home, settle):
        assert server.batches[0]["states"][DOOR]["state"] == "off" and server.batches[0]["events"] == []
        home.change("on", context(user="someone"))
        home.change("on")
        await settle()
        assert [(item["old"], item["new"], item["cause"], item["area_id"]) for item in server.batches[1]["events"]] \
            == [("off", "on", "user", "hall")]
        assert server.batches[1]["states"] == {} and server.batches[1]["seq"] == 2
    play(integration, monkeypatch, server, story)


def test_an_unacknowledged_batch_is_sent_again_unchanged(integration, monkeypatch):
    server = Server(["ack", 1006])

    async def story(home, settle):
        home.change("on")
        await settle()
        assert server.connections == 2
        assert server.batches[1] == server.batches[2]
        assert server.batches[3]["states"][DOOR]["state"] == "on"
    play(integration, monkeypatch, server, story)


def test_a_batch_that_is_refused_three_times_is_given_up_and_counted(integration, monkeypatch):
    server = Server(["ack", 1008, 1008, 1008])

    async def story(home, settle):
        home.change("on")
        await settle()
        assert [batch["seq"] for batch in server.batches[:5]] == [1, 2, 2, 2, 3]
        assert server.batches[4]["dropped"] == 1
    play(integration, monkeypatch, server, story)


@pytest.mark.parametrize("offered", [False, None])
def test_nothing_is_sent_or_kept_while_biflok_does_not_want_events(integration, monkeypatch, offered):
    server = Server(offered=offered)  # None: a Biflok from before house events.
    server.not_found = integration.NotFound()

    async def story(home, settle):
        home.change("on")
        await settle()
        assert server.connections == 0
    assert 300 in play(integration, monkeypatch, server, story)


@pytest.mark.parametrize("missing", [False, True])
def test_a_biflok_that_is_restarting_costs_no_events(integration, monkeypatch, missing):
    """Its database is away (503), or the proxy answers for it (404)."""
    server = Server(offered=None)
    server.not_found = integration.NotFound() if missing else integration.Unavailable()

    async def story(home, settle):
        home.change("on")
        await settle()
        assert server.connections == 0
        server.offered = True
        await settle()
        assert [item["new"] for item in server.batches[0]["events"]] == ["on"]
    play(integration, monkeypatch, server, story)


def test_who_did_it(integration):
    causes = integration.outbox.Causes()
    causes.automated("timer")
    assert causes.of(context("timer")) == "automation"
    assert causes.of(context("x", parent="y", user="someone")) == "automation"
    assert causes.of(context("x", user="someone")) == "user"
    assert causes.of(context("x")) == "device"


def test_a_full_queue_drops_the_oldest_and_says_how_many(integration):
    outbox = integration.outbox.Outbox("entry-1")
    for number in range(integration.outbox.MAX_WAITING + 3):
        outbox.add({"number": number})
    first = outbox.batch(lambda: {"now": "not yet"})
    assert first["dropped"] == 3 and first["events"][0] == {"number": 3} and first["states"] == {}
    with pytest.raises(ValueError):
        outbox.acknowledge(first["seq"] + 1)
    outbox.acknowledge(first["seq"])
    while outbox:
        last = outbox.batch(lambda: {"now": "yes"})
        outbox.acknowledge(last["seq"])
    assert last["states"] == {"now": "yes"} and last["dropped"] == 0
