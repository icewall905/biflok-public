"""The robot vacuum: docked, stopped or sent to a room only when the request asks (turn 1279)."""

from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from biflok import home_vacuum
from biflok.home_scripts import Script
from biflok.home_vacuum import Vacuum
from biflok.settings_store import HomeAssistantSettings
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry

ROOMS = {"office": 1, "master bedroom": 2, "kitchen": 3, "living room": 4, "kidsroom": 5, "hallway": 7}
VACUUMS = {"vacuum.dreamy": Vacuum("vacuum.dreamy", "Dreamy", "cleaning", ROOMS)}
SCRIPTS = {"script.vacuum_clean_living_room": Script("script.vacuum_clean_living_room",
                                                     "Vacuum: Clean Living Room")}


class RoomTests(unittest.TestCase):
    def test_dreame_rooms_are_read_from_its_attribute(self):
        attributes = {"rooms": {"Map 1": [{"id": 4, "name": "Living Room"}, {"id": 7, "name": "Hallway"}]}}
        self.assertEqual(home_vacuum.rooms_of(attributes), {"living room": 4, "hallway": 7})
        self.assertEqual(home_vacuum.rooms_of({}), {})

    def test_the_room_is_the_one_the_request_names(self):
        vacuum = VACUUMS["vacuum.dreamy"]
        self.assertEqual(home_vacuum.asked_room("Vacuum the living room", vacuum, None), "living room")
        self.assertEqual(home_vacuum.asked_room("Clean the kitchen please", vacuum, "kitchen"), "kitchen")
        self.assertIsNone(home_vacuum.asked_room("Clean the garage", vacuum, "garage"))


class VacuumToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.policy = {"enabled": True, "mode": "blocklist", "blocklist": []}
        self.posts: list[tuple[str, dict]] = []
        self.status = 200

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.posts.append((request.url.path, json.loads(request.content)))
        return httpx.Response(self.status, json=[])

    async def invoke(self, text, arguments, scripts=None):
        @asynccontextmanager
        async def transaction():
            yield SimpleNamespace(scalar=AsyncMock(return_value={"control": self.policy}))

        state = SimpleNamespace(db=SimpleNamespace(begin=transaction), secret_box=None)
        tool = home_vacuum.vacuum_tool(state, VACUUMS, text, scripts)
        executor = Executor(Registry([tool]), MemoryLedger(), Approvals(b"fixture"), deadline=5)
        context = Context(uuid4(), Actor("fixture-adult", "adult"), True, frozenset(VACUUMS))
        with (
            patch("biflok.home_vacuum.home_assistant_from_value",
                  return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
            patch("biflok.home_vacuum.client_for", side_effect=lambda settings: httpx.AsyncClient(
                base_url=settings.url, transport=httpx.MockTransport(self.respond))),
        ):
            return await executor.invoke("vacuum_control", arguments, context, Budget())

    async def test_turn_1279_sends_the_vacuum_home(self):
        decision = await self.invoke("Send the vacuum home.",
                                     {"entity_id": "vacuum.dreamy", "action": "return_to_base"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.posts, [("/api/services/vacuum/return_to_base", {"entity_id": "vacuum.dreamy"})])

    async def test_going_home_never_starts_it(self):
        decision = await self.invoke("Send the vacuum home.", {"entity_id": "vacuum.dreamy", "action": "start"})
        self.assertEqual(decision.data["reason"], "explicit_command_required")
        self.assertEqual(self.posts, [])

    async def test_a_stop_the_request_does_not_ask_for_is_refused(self):
        decision = await self.invoke("Where is the vacuum?", {"entity_id": "vacuum.dreamy", "action": "stop"})
        self.assertEqual(decision.data["reason"], "explicit_command_required")
        self.assertEqual(self.posts, [])

    async def test_a_room_runs_the_households_own_script(self):
        decision = await self.invoke("Vacuum the living room.", {
            "entity_id": "vacuum.dreamy", "action": "clean_room", "room": "living room"}, SCRIPTS)
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.posts, [("/api/services/script/turn_on",
                                       {"entity_id": "script.vacuum_clean_living_room"})])

    async def test_a_room_without_a_script_is_one_segment(self):
        decision = await self.invoke("Clean the hallway", {
            "entity_id": "vacuum.dreamy", "action": "clean_room", "room": "hallway"}, SCRIPTS)
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.posts, [("/api/services/dreame_vacuum/vacuum_clean_segment",
                                       {"entity_id": "vacuum.dreamy", "segments": 7})])

    async def test_an_unknown_room_lists_the_rooms(self):
        decision = await self.invoke("Clean the garage", {
            "entity_id": "vacuum.dreamy", "action": "clean_room", "room": "garage"})
        self.assertEqual(decision.data["reason"], "unknown_room")
        self.assertIn("living room", decision.data["rooms"])
        self.assertEqual(self.posts, [])

    async def test_the_saved_policy_is_read_again_at_the_write(self):
        self.policy = {"enabled": True, "mode": "blocklist", "blocklist": ["vacuum.dreamy"]}
        decision = await self.invoke("Send the vacuum home",
                                     {"entity_id": "vacuum.dreamy", "action": "return_to_base"})
        self.assertEqual(decision.data["reason"], "target_forbidden")
        self.assertEqual(self.posts, [])

    def test_the_tool_lists_state_and_rooms(self):
        tool = home_vacuum.vacuum_tool(SimpleNamespace(), VACUUMS, "Send the vacuum home")
        self.assertIn("vacuum.dreamy (Dreamy, now cleaning, rooms:", tool.description)
        self.assertIn("vacuum", tool.keywords)
        self.assertTrue(tool.house_control)


if __name__ == "__main__":
    unittest.main()
