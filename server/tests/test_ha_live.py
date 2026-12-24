"""Home Assistant reads for a turn with no live bridge: the console and Matrix."""

import json
import os
from types import SimpleNamespace
import unittest

import httpx
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import pipeline
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.db import database_url
from biflok.identity import Principal
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.settings_store import SecretBox, save_home_assistant
from biflok.tools.execution import Budget, Executor
from biflok.tools.ha_inspect import FindArguments, HistoryArguments, StateArguments, live_tools
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Approvals
from biflok.tools.registry import Registry

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
STATES = [
    {"entity_id": "sensor.indoor_temperature", "state": "21.4",
     "attributes": {"friendly_name": "Indoor temperature", "unit_of_measurement": "°C"},
     "last_changed": "2026-12-09T09:00:00+00:00"},
    {"entity_id": "sensor.outdoor_temperature", "state": "3.6",
     "attributes": {"friendly_name": "Outdoor temperature", "unit_of_measurement": "°C"}},
    {"entity_id": "sensor.bedroom_temperature", "state": "23.0",
     "attributes": {"friendly_name": "Bedroom temperature", "unit_of_measurement": "°C",
                    "device_class": "temperature"}},
    {"entity_id": "fan.bedroom_fan", "state": "off", "attributes": {"friendly_name": "bedroom fan"}},
    {"entity_id": "light.office", "state": "on", "attributes": {"friendly_name": "Office light"}},
]


def state(**overrides) -> SimpleNamespace:
    values = {
        "db": None, "secret_box": None, "bridge": BridgeCache(), "configured_tools": [],
        "router": Router(Catalog()), "approvals": Approvals(b"fixture"),
        "settings": Settings(api_key="fixture",
                             primary=Backend(url="http://model.test/v1", model="fixture")),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class LiveToolChoiceTests(unittest.TestCase):
    """Which Home Assistant tools a turn without a bridge is offered."""

    def registry(self, *, shared: bool) -> dict:
        turn = Turn(text="What is the indoor temperature?")
        turn._principal = Principal(None, "verified", "matrix", (), None, shared)
        return pipeline.turn_registry(state(), turn).tools

    def test_a_chat_turn_reads_the_saved_connection_instead_of_a_snapshot(self):
        tools = self.registry(shared=False)
        self.assertIn("ha.state", tools)
        self.assertIn("ha.find", tools)
        self.assertIn("ha.history", tools)

    def test_a_shared_room_is_offered_nothing_about_the_house(self):
        tools = self.registry(shared=True)
        self.assertNotIn("ha.state", tools)
        self.assertNotIn("ha.find", tools)

    def test_a_temperature_question_selects_the_sensor_tools(self):
        tools = pipeline.matching_tools(list(self.registry(shared=False).values()),
                                        "What is the indoor temperature?")
        self.assertIn("ha.state", {tool.id for tool in tools})

    def offered(self, *, shared: bool, text: str, search_only: bool = False) -> set[str]:
        turn = Turn(text=text)
        turn._principal = Principal(None, "verified", "matrix", (), None, shared)
        runtime = pipeline.runtime_for(state(), turn, search_only=search_only, request_text=text)
        return set(runtime.registry.tools)

    def test_a_request_with_no_keyword_is_still_offered_the_house(self):
        # The owner's "Please check again" named no tool word, was offered nothing, and the
        # model answered that it had no tools at all.
        tools = self.offered(shared=False, text="Please check again - i tried to fix your access")
        self.assertIn("ha.state", tools)
        self.assertIn("ha.find", tools)

    def test_a_shared_room_is_still_offered_nothing_after_the_filter(self):
        tools = self.offered(shared=True, text="Please check again - i tried to fix your access")
        self.assertFalse([tool for tool in tools if tool.startswith("ha.")])

    def test_a_search_run_does_not_grow_the_house_reads(self):
        tools = self.offered(shared=False, text="anything about the back door", search_only=True)
        self.assertFalse([tool for tool in tools if tool.startswith("ha.")])


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class LiveReadingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.box = SecretBox(Fernet.generate_key().decode())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_settings)
        await save_home_assistant(self.engine, "ha-live-fixture", url="https://ha.test",
                                  token="fixture", box=self.box)
        self.requests: list[httpx.Request] = []

    async def remove_settings(self):
        from sqlalchemy import text
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = 'home_assistant'"))

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/api/states":
            return httpx.Response(200, json=STATES)
        if request.url.path.startswith("/api/states/"):
            entity = request.url.path.rsplit("/", 1)[-1]
            for row in STATES:
                if row["entity_id"] == entity:
                    return httpx.Response(200, json=row)
            return httpx.Response(404, json={"message": "Entity not found."})
        if request.url.path.startswith("/api/history/period/"):
            return httpx.Response(200, json=[[{"state": "21.2", "last_changed": "2026-12-09T08:00:00Z"},
                                              {"state": "21.4", "last_changed": "2026-12-09T09:00:00Z"}]])
        return httpx.Response(404, json={})

    def tools(self) -> dict:
        found = live_tools(state(db=self.engine, secret_box=self.box),
                           transport=httpx.MockTransport(self.answer))
        return {tool.id: tool for tool in found}

    async def test_a_sensor_answers_with_its_state_and_unit(self):
        result = await self.tools()["ha.state"].handler(
            StateArguments(entity="sensor.indoor_temperature"))
        self.assertEqual(result.data["state"], "21.4")
        self.assertEqual(result.data["unit"], "°C")
        self.assertEqual(result.data["name"], "Indoor temperature")
        self.assertEqual(self.requests[0].headers["Authorization"], "Bearer fixture")

    async def test_an_entity_home_assistant_does_not_have_is_reported(self):
        # A guessed name gets the nearest real entities, so the next read is not a guess.
        result = await self.tools()["ha.state"].handler(StateArguments(entity="sensor.office_temperature"))
        self.assertIs(result.data["found"], False)
        self.assertIn("sensor.indoor_temperature", [row["entity"] for row in result.data["similar"]])

    async def test_a_name_finds_the_entities_that_match(self):
        result = await self.tools()["ha.find"].handler(FindArguments(query="temperature"))
        self.assertEqual([item["entity"] for item in result.data["entities"]],
                         ["sensor.indoor_temperature", "sensor.outdoor_temperature",
                          "sensor.bedroom_temperature"])

    async def test_a_room_and_a_reading_together_find_the_one_sensor(self):
        # "how warm is the bedroom" asked ha.find for "bedroom temperature"; the whole query
        # as one string matched nothing, and the turn ran out of tool budget on empty answers.
        result = await self.tools()["ha.find"].handler(
            FindArguments(query="bedroom temperature"))
        self.assertEqual([item["entity"] for item in result.data["entities"]],
                         ["sensor.bedroom_temperature"])

    async def test_a_live_read_is_not_denied_by_a_turn_with_no_snapshot_scope(self):
        # The owner saw "target_forbidden" for every entity because the policy scopes a
        # read to the bridge snapshot, and a turn with no bridge has none.
        turn = Turn(text="What is the indoor temperature?")
        executor = Executor(Registry(self.tools().values()), MemoryLedger(), Approvals(b"fixture"))
        decision = await executor.invoke("ha.state", {"entity": "sensor.indoor_temperature"},
                                         pipeline.turn_context(state(), turn), Budget())
        self.assertEqual((decision.status, decision.data["state"]), ("read", "21.4"))

    async def test_history_still_reads_the_saved_connection(self):
        result = await self.tools()["ha.history"].handler(
            HistoryArguments(entity="sensor.indoor_temperature", hours=6))
        self.assertEqual([item["state"] for item in result.data["events"]], ["21.2", "21.4"])

    async def test_an_unreachable_home_assistant_is_a_tool_error_not_a_crash(self):
        def broken(request):
            raise httpx.ConnectError("no route")

        found = {tool.id: tool for tool in live_tools(
            state(db=self.engine, secret_box=self.box), transport=httpx.MockTransport(broken))}
        with self.assertRaises(LookupError):
            await found["ha.find"].handler(FindArguments(query="temperature"))


class NoConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_without_a_saved_connection_the_tool_says_so(self):
        found = {tool.id: tool for tool in live_tools(state())}
        with self.assertRaises(LookupError) as raised:
            await found["ha.state"].handler(StateArguments(entity="sensor.indoor_temperature"))
        self.assertIn("Home Assistant", str(raised.exception))
