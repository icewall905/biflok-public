"""Home Assistant scripts: only exposed ones, only when named, through the saved policy."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from biflok import home_scripts
from biflok.home_scripts import Script
from biflok.settings_store import HomeAssistantSettings
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry

SCRIPTS = {
    "script.cinema_on": Script("script.cinema_on", "Cinema ON", ("Movies watching on", "Tv on", "Turn TV on")),
    "script.cinema_off": Script("script.cinema_off", "Cinema OFF", ("Tv off", "Turn TV off")),
    "script.all_lights_on": Script("script.all_lights_on", "All lights on"),
    "script.vacuum_clean_hallway": Script("script.vacuum_clean_hallway", "Vacuum: Clean Hallway",
                                          ("Vacuum the hallway", "Clean the hallway")),
    "script.vacuum_clean_living_room": Script("script.vacuum_clean_living_room", "Vacuum: Clean Living Room"),
}


class NamingTests(unittest.TestCase):
    def test_a_script_is_named_by_its_name_an_alias_or_its_id(self):
        cases = {
            "Turn on the TV and excuse my wife.": {"script.cinema_on"},          # turn 604
            "Turn the TV on": {"script.cinema_on"},
            "Turn off the TV": {"script.cinema_off"},
            "Cinema on please": {"script.cinema_on"},
            "Turn all the lights on": {"script.all_lights_on"},
            "Could you vacuum the hallway": {"script.vacuum_clean_hallway"},
            "Vacuum the living room.": {"script.vacuum_clean_living_room"},       # turn 1290
            "Clean the living room.": {"script.vacuum_clean_living_room"},        # turn 1292
            "Hoover the living room": {"script.vacuum_clean_living_room"},
            "Vacuum the kitchen": set(),
            "Turn on the lights": set(),
            "What is on TV tonight?": set(),
            "Turn on the living room lamp": set(),
        }
        for request, expected in cases.items():
            with self.subTest(request=request):
                named = {entity for entity, script in SCRIPTS.items() if home_scripts.names_script(request, script)}
                self.assertEqual(named, expected)

    def test_an_on_or_off_phrase_runs_the_script_before_any_device(self):
        # Turns 1413 and 1913: "Tv on" and "Tv off" are the cinema, whatever else is called TV.
        cases = {
            "Turn on the TV.": ["script.cinema_on"],
            "Turn the TV off": ["script.cinema_off"],
            "Cinema on please": ["script.cinema_on"],
            "Is the TV on?": [],
            "Vacuum the hallway": [],
            "Turn on the kitchen light": [],
            "TV on please": ["script.cinema_on"],
            "switch the tv off": ["script.cinema_off"],
            "Could you turn the TV on now": ["script.cinema_on"],
            # The phrase is only part of what these name: a lamp, or a room's lights.
            "Turn on the TV light": [],
            "turn on the tv lamp": [],
            "turn the TV room ceiling light on": [],
            "Turn off the lights in the TV room": [],
            "Switch off the TV backlight": [],
        }
        for request, expected in cases.items():
            with self.subTest(request=request):
                self.assertEqual([script.id for script in home_scripts.commanded_scripts(request, SCRIPTS)],
                                 expected)

    def test_turn_1412_turn_it_off_names_only_the_cinema_off(self):
        from biflok import home_control
        from biflok.conversation import HistoryMessage
        history = [HistoryMessage(role="user", content="Turn off the. No, wait. Never mind. TV? Maybe TV?"),
                   HistoryMessage(role="assistant", content="Nothing's changed then — TV's still on.")]
        resolved = home_control.house_request("Turn it off.", history)
        self.assertEqual({entity for entity, script in SCRIPTS.items() if home_scripts.names_script(resolved, script)},
                         {"script.cinema_off"})
        self.assertEqual([script.id for script in home_scripts.commanded_scripts(resolved, SCRIPTS)],
                         ["script.cinema_off"])
        resolved = home_control.house_request(
            "Turn it off", [HistoryMessage(role="user", content="is the TV on?"),
                            HistoryMessage(role="assistant", content="Yes.")])
        self.assertEqual([script.id for script in home_scripts.commanded_scripts(resolved, SCRIPTS)],
                         ["script.cinema_off"])

    def test_on_and_off_are_never_keywords_alone(self):
        keywords = home_scripts.script_keywords(SCRIPTS)
        self.assertIn("tv", keywords)
        self.assertIn("cinema", keywords)
        self.assertFalse({"on", "off", "turn"} & set(keywords))


class ScriptToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.policy = {"enabled": True, "mode": "blocklist", "blocklist": []}
        self.posts: list[tuple[str, dict]] = []
        self.status = 200

    def respond(self, request: httpx.Request) -> httpx.Response:
        import json
        self.posts.append((request.url.path, json.loads(request.content)))
        return httpx.Response(self.status, json=[])

    async def invoke(self, text, entity, scripts=SCRIPTS):
        @asynccontextmanager
        async def transaction():
            yield SimpleNamespace(scalar=AsyncMock(return_value={"control": self.policy}))

        state = SimpleNamespace(db=SimpleNamespace(begin=transaction), secret_box=None)
        tool = home_scripts.script_tool(state, scripts, text)
        executor = Executor(Registry([tool]), MemoryLedger(), Approvals(b"fixture"), deadline=5)
        context = Context(uuid4(), Actor("fixture-adult", "adult"), True, frozenset(scripts))
        with (
            patch("biflok.home_scripts.home_assistant_from_value",
                  return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
            patch("biflok.home_scripts.client_for", side_effect=lambda settings: httpx.AsyncClient(
                base_url=settings.url, transport=httpx.MockTransport(self.respond))),
        ):
            return await executor.invoke("ha.script", {"entity_id": entity}, context, Budget())

    async def test_turn_604_starts_the_cinema(self):
        decision = await self.invoke("Turn on the TV and excuse my wife.", "script.cinema_on")
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data, {"name": "Cinema ON", "started": True, "message": "Turning on the TV."})
        self.assertEqual(self.posts, [("/api/services/script/turn_on", {"entity_id": "script.cinema_on"})])

    async def test_a_script_the_request_does_not_name_is_refused(self):
        decision = await self.invoke("Turn on the TV", "script.all_lights_on")
        self.assertEqual(decision.data["reason"], "explicit_command_required")
        decision = await self.invoke("Turn on the TV", "script.cinema_off")
        self.assertEqual(decision.data["reason"], "explicit_command_required")
        self.assertEqual(self.posts, [])

    async def test_a_script_that_is_not_exposed_is_never_a_target(self):
        decision = await self.invoke("Unlock the front door", "script.unlock_front_door")
        self.assertEqual((decision.status, decision.reason), ("denied", "target_forbidden"))
        self.assertEqual(self.posts, [])

    async def test_the_saved_policy_is_read_again_at_the_write(self):
        self.policy = {"enabled": True, "mode": "blocklist", "blocklist": ["script.cinema_on"]}
        decision = await self.invoke("Turn on the TV", "script.cinema_on")
        self.assertEqual(decision.data["reason"], "target_forbidden")
        self.assertEqual(self.posts, [])

    async def test_a_refused_start_says_so(self):
        self.status = 400
        decision = await self.invoke("Turn on the TV", "script.cinema_on")
        self.assertEqual((decision.status, decision.data["reason"]), ("unverified", "refused"))

    async def test_the_fast_path_start_reads_the_policy_again(self):
        @asynccontextmanager
        async def transaction():
            yield SimpleNamespace(scalar=AsyncMock(return_value={"control": self.policy}))

        state = SimpleNamespace(db=SimpleNamespace(begin=transaction), secret_box=None)
        with (
            patch("biflok.home_scripts.home_assistant_from_value",
                  return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
            patch("biflok.home_scripts.client_for", side_effect=lambda settings: httpx.AsyncClient(
                base_url=settings.url, transport=httpx.MockTransport(self.respond))),
        ):
            output = await home_scripts.start_script(state, SCRIPTS["script.cinema_on"])
            self.assertEqual((output.verified, output.data), (True, {"name": "Cinema ON", "started": True, "message": "Turning on the TV."}))
            self.policy = {"enabled": True, "mode": "blocklist", "blocklist": ["script.cinema_off"]}
            output = await home_scripts.start_script(state, SCRIPTS["script.cinema_off"])
            self.assertEqual(output.data["reason"], "target_forbidden")
        self.assertEqual(self.posts, [("/api/services/script/turn_on", {"entity_id": "script.cinema_on"})])

    def test_the_tool_lists_only_the_scripts_it_was_given(self):
        tool = home_scripts.script_tool(SimpleNamespace(), SCRIPTS, "Turn on the TV")
        self.assertIn("script.cinema_on (Cinema ON, Movies watching on, Tv on, Turn TV on)", tool.description)
        self.assertNotIn("unlock", tool.description)
        self.assertTrue(tool.house_control)


if __name__ == "__main__":
    unittest.main()
