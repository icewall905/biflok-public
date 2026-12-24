"""Verify Home Assistant control with synthetic entities and an HTTP fixture."""

import json
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, db, home_control, lights
from biflok.api import create_app
from biflok.bridge import BridgeCache, EntityState
from biflok.config import Backend, SatelliteLightPilot, Settings
from biflok.settings_store import HomeAssistantSettings, HomeControlSettings, SecretBox, save_home_assistant
from biflok.tools.execution import Budget, Executor
from biflok.tools.fixtures import LAMP, LIGHT, LIGHT_ROWS, MEMBERS, ROOM
from biflok.tools.ledger import MemoryLedger
from biflok.tools.replay import ReplayRequest, replay
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry


class Fixture:
    def __init__(self):
        self.calls = []
        self.posts = []
        self.states = {"light.reading_lamp": "on", "switch.coffee": "on", "cover.blinds": "open"}
        self.names = {"light.reading_lamp": "Reading Lamp", "switch.coffee": "Coffee", "cover.blinds": "Blinds"}
        # What each light advertises, and where a write leaves it.
        self.attributes = {
            "light.reading_lamp": {
                "brightness": 128, "color_temp_kelvin": 2700, "color_mode": "color_temp",
                "supported_color_modes": ["color_temp", "xy"],
                "min_color_temp_kelvin": 2202, "max_color_temp_kelvin": 6535,
            },
            "light.bathroom": {"brightness": 51, "supported_color_modes": ["brightness"]},
            "light.kitchen": {"entity_id": ["light.kitchen_ceiling", "light.kitchen_hue"],
                              "brightness": 128, "color_temp_kelvin": 2700, "color_mode": "color_temp",
                              "supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2202,
                              "max_color_temp_kelvin": 6535},
            "light.kitchen_ceiling": {"brightness": 128, "color_temp_kelvin": 2700, "color_mode": "color_temp",
                                      "supported_color_modes": ["color_temp", "xy"],
                                      "min_color_temp_kelvin": 2202, "max_color_temp_kelvin": 6535},
            "light.kitchen_hue": {"brightness": 128, "color_temp_kelvin": 2700, "color_mode": "color_temp",
                                  "supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2202,
                                  "max_color_temp_kelvin": 6535},
            "light.hall": {"brightness": 128, "color_temp_kelvin": 3000, "color_mode": "color_temp",
                           "supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2202,
                           "max_color_temp_kelvin": 6535},
            "light.living_room": {
                "entity_id": ["light.reading_lamp"], "brightness": 255,
                "supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2202,
                "max_color_temp_kelvin": 6535,
            },
        }
        self.names |= {"light.bathroom": "Bathroom light", "light.living_room": "Living room"}
        self.names["light.hall"] = "Hall light"
        self.names |= {"light.kitchen": "Kitchen", "light.kitchen_ceiling": "Kitchen ceiling",
                       "light.kitchen_hue": "Kitchen Hue"}
        self.states |= {"light.bathroom": "on", "light.living_room": "on"}
        self.states |= {"light.hall": "on", "light.kitchen": "on",
                        "light.kitchen_ceiling": "on", "light.kitchen_hue": "on"}
        self.ignore_write = False

    def respond(self, request):
        path = request.url.path
        self.calls.append((request.method, path))
        if request.method == "POST":
            data = json.loads(request.content)
            self.posts.append(data)
            entity_id = data["entity_id"]
            state = {"turn_off": "off", "turn_on": "on", "close_cover": "closed"}[path.rsplit("/", 1)[-1]]
            if not self.ignore_write:
                self.states[entity_id] = state
                attributes = self.attributes.setdefault(entity_id, {})
                if "brightness_pct" in data:
                    attributes["brightness"] = round(data["brightness_pct"] * 255 / 100)
                if "color_temp_kelvin" in data:
                    attributes["color_temp_kelvin"] = data["color_temp_kelvin"]
                    attributes["color_mode"] = "color_temp"
                if "color_name" in data:
                    attributes["color_mode"] = "hs"
                    attributes["hs_color"] = [lights.HUES.get(data["color_name"], 0), 100]
                    attributes.pop("color_temp_kelvin", None)
            return httpx.Response(200, json=[])
        if path == "/api/states":
            return httpx.Response(200, json=[
                {"entity_id": key, "state": state, "attributes": {"friendly_name": self.names[key]}}
                for key, state in self.states.items()
            ])
        entity_id = path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"state": self.states[entity_id],
                                         "attributes": {**self.attributes.get(entity_id, {}),
                                                        "friendly_name": self.names[entity_id]}}) if (
            entity_id in self.states) else httpx.Response(404, json={})

    def client(self, settings):
        return home_control.client_for(settings, transport=httpx.MockTransport(self.respond))

    @property
    def writes(self):
        return [path for method, path in self.calls if method == "POST"]


class ConfirmationTests(unittest.IsolatedAsyncioTestCase):
    async def test_unconfirmed_state_does_not_repeat_service_call(self):
        fixture = Fixture()
        fixture.ignore_write = True
        with patch.object(home_control, "CONFIRM_SECONDS", .1), patch.object(home_control, "POLL_SECONDS", .05):
            async with fixture.client(HomeAssistantSettings(url="https://ha.example", token="fixture")) as client:
                answer = await home_control.apply_control(
                    client, home_control.Command("off", "Reading Lamp"), HomeControlSettings(enabled=True, mode="all"),
                )
        self.assertEqual(answer, "Home Assistant took the command, but Reading Lamp still reads on.")
        self.assertEqual(fixture.writes, ["/api/services/homeassistant/turn_off"])
        self.assertEqual(fixture.states["light.reading_lamp"], "on")

    async def test_same_named_lamps_in_two_rooms_are_left_untouched(self):
        fixture = Fixture()
        fixture.names["light.bathroom"] = fixture.names["light.reading_lamp"]
        async with fixture.client(HomeAssistantSettings(url="https://ha.example", token="fixture")) as client:
            answer = await home_control.apply_control(
                client, home_control.Command("off", "Reading Lamp"), HomeControlSettings(enabled=True, mode="all"),
            )
        self.assertIn("More than one entity", answer)
        self.assertEqual(fixture.writes, [])
        self.assertTrue(all(fixture.states[entity] == "on" for entity in ("light.bathroom", "light.reading_lamp")))

    async def stalled(self, fault, *, lands=True, before_fault=None):
        """Run the bathroom pilot command against a Home Assistant whose service call fails."""
        fixture = Fixture()
        fixture.states["light.bathroom"] = "off"

        def respond(request):
            if request.method == "POST":
                if lands:
                    fixture.respond(request)
                raise fault("stalled", request=request)
            if before_fault and not fixture.calls:
                fixture.calls.append((request.method, request.url.path))
                raise before_fault("stalled", request=request)
            return fixture.respond(request)

        pilot = SatelliteLightPilot(satellite_id="bathroom", device_id="bathroom",
                                    target="light.bathroom", policy_alias="light.bathroom")
        report = {}
        settings = HomeAssistantSettings(url="https://ha.example", token="fixture")
        with patch.object(home_control, "CONFIRM_SECONDS", .3), patch.object(home_control, "POLL_SECONDS", .05):
            async with home_control.client_for(settings, transport=httpx.MockTransport(respond)) as client:
                answer = await home_control.apply_control(
                    client, home_control.Command("on", "bathroom light"),
                    HomeControlSettings(enabled=True, mode="all"), satellite=pilot, report=report,
                )
        return answer, report, fixture

    async def test_a_service_call_that_times_out_but_lands_is_confirmed_by_reading(self):
        answer, report, fixture = await self.stalled(httpx.ReadTimeout)
        self.assertEqual(answer, "Bathroom light is on.")
        self.assertEqual(report["status"], "confirmed")
        self.assertIsNone(report["sent"])
        self.assertEqual(report["error"], "ReadTimeout")
        self.assertEqual(report["entity"], "light.bathroom")
        self.assertEqual(len(fixture.posts), 1)

    async def test_a_service_call_that_times_out_and_never_lands_says_so(self):
        answer, report, fixture = await self.stalled(httpx.ReadTimeout, lands=False)
        self.assertIn("didn't answer in time", answer)
        self.assertEqual((report["status"], report["step"]), ("timeout", "confirm"))
        self.assertEqual(report["observed"], "off")
        self.assertGreater(report["polls"], 1)
        self.assertEqual(len(fixture.posts), 0)

    async def test_an_unreachable_home_assistant_sent_nothing(self):
        answer, report, _ = await self.stalled(httpx.ConnectError, lands=False)
        self.assertIn("nothing was sent", answer)
        self.assertEqual((report["status"], report["step"], report["sent"]), ("unreachable", "service", False))

    async def test_a_stalled_read_before_the_write_sends_nothing(self):
        answer, report, fixture = await self.stalled(httpx.ReadTimeout, before_fault=httpx.ReadTimeout)
        self.assertIn("didn't send", answer)
        self.assertEqual((report["status"], report["step"], report["sent"]), ("timeout", "before", False))
        self.assertFalse(fixture.posts)

    async def test_an_accepted_command_names_the_state_it_left(self):
        fixture = Fixture()
        fixture.ignore_write = True
        fixture.states["light.bathroom"] = "unavailable"
        report = {}
        with patch.object(home_control, "CONFIRM_SECONDS", .1), patch.object(home_control, "POLL_SECONDS", .05):
            async with fixture.client(HomeAssistantSettings(url="https://ha.example", token="fixture")) as client:
                answer = await home_control.apply_control(
                    client, home_control.Command("on", "light.bathroom"), HomeControlSettings(enabled=True, mode="all"),
                    report=report,
                )
        self.assertEqual(answer, "Home Assistant took the command, but Bathroom light is unavailable.")
        self.assertEqual((report["status"], report["sent"], report["http_status"]), ("unconfirmed", True, 200))

    async def test_satellite_uses_saved_lists_for_non_pilot_targets(self):
        fixture = Fixture()
        pilot = SatelliteLightPilot(satellite_id="office", device_id="office",
                                    target="light.office_ceiling", policy_alias="light.office")
        command = home_control.Command("off", "light.reading_lamp")
        async with fixture.client(HomeAssistantSettings(url="https://ha.example", token="fixture")) as client:
            for policy in (
                HomeControlSettings(enabled=True, mode="allowlist", allowlist={"light.office"}),
                HomeControlSettings(enabled=True, mode="blocklist", blocklist={"light.reading_lamp"}),
            ):
                answer = await home_control.apply_control(client, command, policy, satellite=pilot)
                self.assertIn("don't allow", answer)
            self.assertEqual(fixture.calls, [])
            answer = await home_control.apply_control(
                client, command, HomeControlSettings(enabled=True, mode="allowlist",
                                                     allowlist={"light.reading_lamp"}), satellite=pilot,
            )
        self.assertIn("is off", answer)
        self.assertEqual(fixture.writes, ["/api/services/homeassistant/turn_off"])

    async def test_a_blocked_alias_does_not_resolve_to_another_entity(self):
        fixture = Fixture()
        fixture.names["switch.coffee"] = "Reading Lamp"
        async with fixture.client(HomeAssistantSettings(url="https://ha.example", token="fixture")) as client:
            answer = await home_control.apply_control(
                client, home_control.Command("off", "Reading Lamp"),
                HomeControlSettings(enabled=True, mode="blocklist", blocklist={"light.reading_lamp"}),
            )
        self.assertIn("More than one entity", answer)
        self.assertFalse(fixture.writes)



class LightStateTests(unittest.IsolatedAsyncioTestCase):
    """A level, a step and a colour, applied through the usual policy and ledger."""

    def setUp(self):
        self.fixture = Fixture()
        self.policy = {"enabled": True, "mode": "all"}

    def state(self, snapshot=None):
        @asynccontextmanager
        async def transaction():
            yield SimpleNamespace(scalar=AsyncMock(return_value={"control": self.policy}))

        bridge = BridgeCache()
        bridge.snapshots["fixture"] = (object(), {
            entity: EntityState(state=value)
            for entity, value in (self.fixture.states if snapshot is None else snapshot).items()
        })
        return SimpleNamespace(
            db=SimpleNamespace(begin=transaction), secret_box=None, bridge=bridge,
            settings=Settings(api_key="fixture", primary=Backend(url="https://fixture.test", model="fixture")),
            approvals=Approvals(b"fixture"), **getattr(self, "extra_state", {}),
        )

    async def invoke(self, text, values, targets=("light.reading_lamp",), policy_alias=None, snapshot=None):
        return (await self.invoke_all(text, [values], targets, policy_alias, snapshot))[0]

    async def invoke_all(self, text, calls, targets=("light.reading_lamp",), policy_alias=None, snapshot=None):
        """Several calls on one tool, as one turn makes them."""
        state = self.state(snapshot)
        tool = home_control.light_tool(state, list(targets), ("light",), text,
                                       policy_alias=policy_alias, bridge_id="fixture")
        executor = Executor(Registry([tool]), MemoryLedger(), Approvals(b"fixture"), deadline=5)
        context = Context(uuid4(), Actor("fixture-adult", "adult"), True, frozenset(targets))
        return [await self.call(executor, context, values) for values in calls]

    async def call(self, executor, context, values):
        with (
            patch("biflok.home_control.home_assistant_from_value",
                  return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
            patch("biflok.home_control.client_for", side_effect=lambda settings: httpx.AsyncClient(
                base_url=settings.url, transport=httpx.MockTransport(self.fixture.respond))),
        ):
            return await executor.invoke("light_control", values, context, Budget())

    def brightness(self, entity="light.reading_lamp"):
        return round(self.fixture.attributes[entity]["brightness"] / 255 * 100)

    async def test_a_mood_is_applied_with_the_house_percentage_and_colour(self):
        # No action named: a level alone is a request to set one.
        decision = await self.invoke("Make the reading lamp cosy",
                                     {"entity_id": "light.reading_lamp", "level": "cosy"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.brightness(), 20)
        self.assertEqual(self.fixture.attributes["light.reading_lamp"]["color_temp_kelvin"], 2202)
        self.assertEqual(decision.data["name"], "Reading Lamp")

    async def test_the_house_floor_holds_for_the_lowest_level(self):
        decision = await self.invoke("Take the reading lamp down to its lowest",
                                     {"entity_id": "light.reading_lamp", "action": "set", "level": "min"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.fixture.posts[-1]["brightness_pct"], 1)
        self.assertEqual(self.brightness(), 1)

    async def test_a_percentage_is_applied_as_asked(self):
        decision = await self.invoke("Dim the reading lamp to 40 percent",
                                     {"entity_id": "light.reading_lamp", "action": "set", "percent": 40})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.fixture.posts[-1]["brightness_pct"], 40)

    async def test_a_step_is_taken_from_what_the_lamp_already_has(self):
        decision = await self.invoke("Turn the reading lamp down",
                                     {"entity_id": "light.reading_lamp", "action": "set", "relative": "down"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.fixture.posts[-1]["brightness_pct"], 37.5)

    async def test_warmer_steps_from_the_lamp_temperature_and_stops_at_its_range(self):
        decision = await self.invoke("Make the reading lamp warmer",
                                     {"entity_id": "light.reading_lamp", "action": "set", "warmth_step": "warmer"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.fixture.attributes["light.reading_lamp"]["color_temp_kelvin"], 2202)

    async def test_a_colour_the_request_never_named_is_refused(self):
        decision = await self.invoke("Make the reading lamp cosy",
                                     {"entity_id": "light.reading_lamp", "action": "set", "color": "red"})
        self.assertEqual(decision.data["reason"], "explicit_command_required")
        self.assertEqual(self.fixture.writes, [])

    async def test_a_white_only_bulb_refuses_a_colour_without_writing(self):
        decision = await self.invoke("Make the bathroom light red",
                                     {"entity_id": "light.bathroom", "action": "set", "color": "red"},
                                     targets=("light.bathroom",))
        self.assertEqual(decision.data["reason"], "unsupported")
        self.assertEqual(decision.data["dropped"], ["color"])
        # A bulb with no white point at all can only be dimmed instead.
        self.assertEqual((decision.data["requested_color"], decision.data["offer"]), ("red", "dim"))
        self.assertEqual(self.fixture.writes, [])

    async def test_a_colour_on_a_temperature_only_lamp_offers_warm_and_dim(self):
        decision = await self.invoke("Make the hall light red",
                                     {"entity_id": "light.hall", "action": "set", "color": "red"},
                                     targets=("light.hall",))
        self.assertEqual(decision.data["reason"], "unsupported")
        self.assertEqual((decision.data["requested_color"], decision.data["offer"]), ("red", "warm and dim"))
        self.assertEqual(self.fixture.writes, [])

    async def test_a_white_only_bulb_keeps_the_brightness_and_names_the_dropped_colour(self):
        decision = await self.invoke("Make the bathroom light red at 40 percent",
                                     {"entity_id": "light.bathroom", "action": "set", "color": "red", "percent": 40},
                                     targets=("light.bathroom",))
        self.assertEqual(decision.status, "applied")
        self.assertIsNone(decision.data["color"])
        self.assertEqual(decision.data["dropped"], ["color"])

    async def test_a_colour_is_reported_once_the_lamp_shows_it(self):
        decision = await self.invoke("Make the reading lamp blue",
                                     {"entity_id": "light.reading_lamp", "action": "set", "color": "blue"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data["color"], "blue")

    async def test_a_sweep_lets_the_model_turn_off_another_room(self):
        decision = await self.invoke("Turn off everything but the bathroom",
                                     {"entity_id": "light.reading_lamp", "action": "off"},
                                     targets=("light.reading_lamp", "light.bathroom"))
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.fixture.writes[-1], "/api/services/light/turn_off")

    SEQUENCE = "Lets turn on all the kitchen lights and then turn off the kitchen ceiling light"
    KITCHEN = ("light.kitchen", "light.kitchen_ceiling", "light.kitchen_hue", "light.bathroom")

    async def test_a_sequence_writes_each_command_it_names(self):
        self.fixture.states["light.kitchen_hue"] = "off"
        on = await self.invoke(self.SEQUENCE, {"entity_id": "light.kitchen_hue", "action": "on"}, targets=self.KITCHEN)
        self.assertEqual(on.status, "applied")
        self.assertEqual(self.fixture.writes[-1], "/api/services/light/turn_on")
        off = await self.invoke(self.SEQUENCE, {"entity_id": "light.kitchen_ceiling", "action": "off"},
                                targets=self.KITCHEN)
        self.assertEqual(off.status, "applied")
        self.assertEqual(self.fixture.writes[-1], "/api/services/light/turn_off")

    async def test_one_verb_for_two_lamps_writes_both(self):
        # Turn 596: "Turn on the living room floor lamp and Lord Hugo" was refused for both.
        lamps = ("light.living_room_floor_lamp_2", "light.lordhugo_switch", "light.kitchen")
        for lamp in lamps:
            self.fixture.states[lamp] = "off"
            self.fixture.names[lamp] = lamp
            self.fixture.attributes[lamp] = {"supported_color_modes": ["onoff"]}
        text = "Turn on the living room floor lamp and Lord Hugo."
        for lamp in lamps[:2]:
            with self.subTest(lamp=lamp):
                decision = await self.invoke(text, {"entity_id": lamp, "action": "on"}, targets=lamps)
                self.assertEqual(decision.status, "applied")
        refused = await self.invoke(text, {"entity_id": "light.kitchen", "action": "on"}, targets=lamps)
        self.assertEqual(refused.data["reason"], "requested_target_mismatch")
        wrong_way = await self.invoke(text, {"entity_id": "light.lordhugo_switch", "action": "off"}, targets=lamps)
        self.assertEqual(wrong_way.data["reason"], "explicit_command_required")

    async def test_a_sequence_refuses_a_lamp_no_command_names(self):
        for values, reason in (
            ({"entity_id": "light.kitchen", "action": "off"}, "requested_target_mismatch"),
            ({"entity_id": "light.bathroom", "action": "on"}, "requested_target_mismatch"),
        ):
            with self.subTest(values=values):
                decision = await self.invoke(self.SEQUENCE, values, targets=self.KITCHEN)
                self.assertEqual(decision.data["reason"], reason)
        self.assertEqual(self.fixture.writes, [])

    async def test_a_sequence_reaches_a_lamp_by_its_area(self):
        self.fixture.states["light.mood_light"] = "off"
        self.fixture.names["light.mood_light"] = "Mood light"
        self.fixture.attributes["light.mood_light"] = {"supported_color_modes": ["onoff"]}
        self.extra_state = {"home_light_areas": {"light.mood_light": "Kitchen"}}
        decision = await self.invoke(self.SEQUENCE, {"entity_id": "light.mood_light", "action": "on"},
                                     targets=(*self.KITCHEN, "light.mood_light"))
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.fixture.writes[-1], "/api/services/light/turn_on")

    async def test_an_earlier_clause_may_not_undo_a_later_one(self):
        self.fixture.states["light.kitchen_hue"] = "off"
        off, group_on, hue_on = await self.invoke_all(self.SEQUENCE, [
            {"entity_id": "light.kitchen_ceiling", "action": "off"},
            {"entity_id": "light.kitchen", "action": "on"},
            {"entity_id": "light.kitchen_hue", "action": "on"},
        ], targets=self.KITCHEN)
        self.assertEqual(off.status, "applied")
        # The kitchen group holds the ceiling, so switching it on would undo the off.
        self.assertEqual(group_on.data["reason"], "out_of_order")
        # A lamp the later clause never touched may still follow.
        self.assertEqual(hue_on.status, "applied")
        self.assertEqual(self.fixture.states["light.kitchen_ceiling"], "off")

    EXCEPT = "Turn on all the kitchen lights except the ceiling light"

    async def test_a_room_sweep_reaches_every_lamp_but_the_one_kept(self):
        for entity in ("light.kitchen_hue", "light.mood_light"):
            self.fixture.states[entity] = "off"
        self.fixture.names["light.mood_light"] = "Mood light"
        self.fixture.attributes["light.mood_light"] = {"supported_color_modes": ["onoff"]}
        self.extra_state = {"home_light_areas": {"light.mood_light": "Kitchen"}}
        hue, plug, ceiling, group, bathroom = await self.invoke_all(self.EXCEPT, [
            {"entity_id": "light.kitchen_hue", "action": "on"},
            {"entity_id": "light.mood_light", "action": "on"},
            {"entity_id": "light.kitchen_ceiling", "action": "on"},
            {"entity_id": "light.kitchen", "action": "on"},
            {"entity_id": "light.bathroom", "action": "on"},
        ], targets=(*self.KITCHEN, "light.mood_light"))
        self.assertEqual((hue.status, plug.status), ("applied", "applied"))
        # The ceiling is kept out, and so is the kitchen group that holds it.
        self.assertEqual((ceiling.data["reason"], group.data["reason"]), ("excluded_light", "excluded_light"))
        self.assertEqual(bathroom.data["reason"], "requested_target_mismatch")
        self.assertEqual(len(self.fixture.writes), 2)

    async def test_a_room_sweep_needs_no_exception(self):
        self.fixture.states["light.kitchen_hue"] = "off"
        decision = await self.invoke("Turn on all the kitchen lights", {"entity_id": "light.kitchen_hue", "action": "on"},
                                     targets=self.KITCHEN)
        self.assertEqual(decision.status, "applied")

    async def test_a_room_sweep_holds_to_its_action(self):
        decision = await self.invoke(self.EXCEPT, {"entity_id": "light.kitchen_hue", "action": "off"},
                                     targets=self.KITCHEN)
        self.assertEqual(decision.data["reason"], "explicit_command_required")

    def test_a_room_sweep_parses_its_room_and_exclusions(self):
        self.assertEqual(home_control.room_sweep(self.EXCEPT), home_control.RoomSweep("on", "kitchen", ("ceiling",)))
        self.assertEqual(home_control.room_sweep("Switch all the living room lamps off but not Wesley or the TV"), None)
        self.assertEqual(home_control.room_sweep("Turn all the living room lights off"),
                         home_control.RoomSweep("off", "living room"))
        for text in ("Turn on all the lights", "Turn on the kitchen light",
                     "Turn on all the kitchen lights if it is dark"):
            with self.subTest(text=text):
                self.assertIsNone(home_control.room_sweep(text))

    async def test_turn_507_the_light_in_a_room_is_that_room_light(self):
        self.fixture.states["light.hall"] = "on"
        decision = await self.invoke("Turn off the light in the hall.", {"entity_id": "light.hall", "action": "off"},
                                     targets=("light.hall", "light.bathroom"))
        self.assertEqual(decision.status, "applied")

    async def test_a_lamp_no_name_matches_exactly_may_answer_by_its_words(self):
        decision = await self.invoke("Turn off the bathroom lamp", {"entity_id": "light.bathroom", "action": "off"},
                                     targets=("light.bathroom", "light.reading_lamp"))
        self.assertEqual(decision.status, "applied")
        other = await self.invoke("Turn off the bathroom lamp", {"entity_id": "light.reading_lamp", "action": "off"},
                                  targets=("light.bathroom", "light.reading_lamp"))
        self.assertEqual(other.data["reason"], "requested_target_mismatch")

    async def test_an_exact_name_elsewhere_wins_over_shared_words(self):
        decision = await self.invoke("Turn on the kitchen light", {"entity_id": "light.kitchen_hue", "action": "on"},
                                     targets=self.KITCHEN)
        self.assertEqual((decision.data["reason"], decision.data["named"]),
                         ("requested_target_mismatch", ["light.kitchen"]))
        self.assertIn("hint", decision.data)

    KIDS = [home_control.Entity("light.kids_night_light", "Kids night light", "off"),
            home_control.Entity("light.kids_room_light", "Kids room light", "off"),
            home_control.Entity("light.kids_ceiling", "Kids room ceiling", "off"),
            home_control.Entity("switch.kids_room_light", "Kids room plug", "off")]

    def test_turns_2941_and_2944_the_kids_lights_by_the_names_people_say(self):
        for said, entity in (("the kids nightlight", "light.kids_night_light"),
                             ("the kids' night light", "light.kids_night_light"),
                             ("the kids light", "light.kids_room_light"),
                             ("the kids room light", "light.kids_room_light")):
            with self.subTest(said=said):
                self.assertEqual(home_control.find_entity(said, self.KIDS)[0].id, entity)
        self.assertIsNone(home_control.find_entity("the kids lamp thing", self.KIDS)[0])

    async def test_turns_2941_and_2944_the_light_tool_holds_to_the_same_names(self):
        lamps = ("light.kids_night_light", "light.kids_room_light")
        for lamp, name in zip(lamps, ("Kids night light", "Kids room light")):
            self.fixture.states[lamp] = "off"
            self.fixture.names[lamp] = name
            self.fixture.attributes[lamp] = {"supported_color_modes": ["onoff"]}
        self.extra_state = {"home_light_aliases": {"kids night light": lamps[0], "kids room light": lamps[1]}}
        night = await self.invoke("Turn on the kids nightlight", {"entity_id": lamps[0], "action": "on"}, targets=lamps)
        self.assertEqual(night.status, "applied")
        room = await self.invoke("Turn on the kids light", {"entity_id": lamps[1], "action": "on"}, targets=lamps)
        self.assertEqual(room.status, "applied")
        wrong = await self.invoke("Turn on the kids light", {"entity_id": lamps[0], "action": "on"}, targets=lamps)
        self.assertEqual((wrong.data["reason"], wrong.data["named"]), ("requested_target_mismatch", [lamps[1]]))

    async def test_turn_2945_a_lamp_said_to_be_on_is_still_sent_the_command(self):
        decision = await self.invoke("Turn on the reading lamp", {"entity_id": "light.reading_lamp", "action": "on"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.fixture.writes, ["/api/services/light/turn_on"])

    def test_turn_528_a_forgotten_lamp_takes_the_previous_action(self):
        from types import SimpleNamespace
        history = [SimpleNamespace(role="user", content=self.EXCEPT),
                   SimpleNamespace(role="assistant", content="The kitchen lights are on, except the ceiling.")]
        self.assertEqual(home_control.light_request("You forgot the mood light", history), "Turn on the mood light")
        self.assertEqual(home_control.light_request("and the hall light too", history), "Turn on the hall light")
        for text in ("and the hallway too", "what about the weather", "You forgot to tell me"):
            with self.subTest(text=text):
                self.assertEqual(home_control.light_request(text, history), text)
        # With nothing before it, there is no change to repeat.
        self.assertEqual(home_control.light_request("You forgot the mood light", []), "You forgot the mood light")

    def test_the_light_list_is_grouped_by_room_with_groups_and_indicators_apart(self):
        from types import SimpleNamespace
        state = SimpleNamespace(home_light_groups={"light.livingroomfloor": ("light.living_room_ceiling",)},
                                home_light_aliases={})
        text = home_control.light_catalogue(state, [
            "light.living_room_ceiling", "light.mood_light", "light.livingroomfloor",
            "light.living_room_co2_sensor_status_led", "light.hall"],
            {"light.living_room_ceiling": "Living Room", "light.mood_light": "Living Room"})
        self.assertEqual(text, "Lamps by area: Living Room: light.living_room_ceiling, light.mood_light; "
                               "No area: light.hall. Groups, which switch every lamp listed with them: "
                               "light.livingroomfloor (switches light.living_room_ceiling). Indicators, not "
                               "lamps; leave them alone unless named: light.living_room_co2_sensor_status_led.")

    def test_a_sequence_parses_only_plain_commands(self):
        self.assertEqual(home_control.light_sequence(self.SEQUENCE), [
            home_control.Command("on", "all the kitchen lights"),
            home_control.Command("off", "the kitchen ceiling light"),
        ])
        self.assertEqual(home_control.light_sequence("Turn on the hall light, then switch off the bathroom light"), [
            home_control.Command("on", "the hall light"), home_control.Command("off", "the bathroom light"),
        ])
        # One verb shared by several lamps (turn 596).
        self.assertEqual(home_control.light_sequence("Turn on the living room floor lamp and Lord Hugo."), [
            home_control.Command("on", "the living room floor lamp"), home_control.Command("on", "Lord Hugo"),
        ])
        self.assertEqual(home_control.light_sequence("Switch off the hall light, the desk lamp and the porch"), [
            home_control.Command("off", "the hall light"), home_control.Command("off", "the desk lamp"),
            home_control.Command("off", "the porch"),
        ])
        for text in ("Turn on the hall light and turn off the bathroom light if it is late",
                     "Turn on the hall light and the porch if it is late",
                     "Turn on the hall light or the porch",
                     "Turn on the hall light or turn off the bathroom light",
                     "Turn on the hall light and tell me the weather"):
            with self.subTest(text=text):
                self.assertEqual(home_control.light_sequence(text), [])

    async def test_a_sweep_never_turns_off_the_room_it_keeps(self):
        decision = await self.invoke("Turn off everything but the bathroom",
                                     {"entity_id": "light.bathroom", "action": "off"},
                                     targets=("light.reading_lamp", "light.bathroom"))
        self.assertEqual(decision.data["reason"], "explicit_command_required")
        self.assertEqual(self.fixture.writes, [])

    async def test_dim_never_turns_a_light_off(self):
        decision = await self.invoke("Dim the reading lamp",
                                     {"entity_id": "light.reading_lamp", "action": "off", "level": "dim"})
        self.assertEqual(decision.data["reason"], "explicit_command_required")
        self.assertEqual(self.fixture.writes, [])

    async def test_a_step_on_a_dark_lamp_does_not_light_it(self):
        self.fixture.states["light.reading_lamp"] = "off"
        self.fixture.attributes["light.reading_lamp"].pop("brightness")
        for values in ({"relative": "down"}, {"warmth_step": "warmer"}, {"step": -20}):
            with self.subTest(values=values):
                decision = await self.invoke("Turn the reading lamp down a bit warmer",
                                             {"entity_id": "light.reading_lamp", "action": "set", **values})
                self.assertEqual(decision.data["reason"], "light_off")
        self.assertEqual(self.fixture.writes, [])

    async def test_warmer_on_a_dark_lamp_does_not_light_it_even_as_a_named_warmth(self):
        self.fixture.states["light.reading_lamp"] = "off"
        self.fixture.attributes["light.reading_lamp"].pop("brightness")
        decision = await self.invoke("Make the reading lamp warmer",
                                     {"entity_id": "light.reading_lamp", "warmth": "warm"})
        self.assertEqual(decision.data["reason"], "light_off")
        self.assertEqual(self.fixture.writes, [])

    async def test_a_level_on_a_dark_lamp_lights_it(self):
        self.fixture.states["light.reading_lamp"] = "off"
        self.fixture.attributes["light.reading_lamp"].pop("brightness")
        decision = await self.invoke("Set the reading lamp to 40%",
                                     {"entity_id": "light.reading_lamp", "action": "set", "percent": 40})
        self.assertEqual(decision.status, "applied")

    def test_light_aliases_prefer_own_names_and_drop_shared_ones(self):
        rows = [home_control.Entity("light.office", "Office light"),
                home_control.Entity("light.office_hue", "Office"),
                home_control.Entity("light.hall_a", "Hall"), home_control.Entity("light.hall_b", "Hall")]
        aliases = home_control.light_aliases(rows)
        self.assertEqual(aliases["office light"], "light.office")
        self.assertEqual(aliases["office"], "light.office_hue")
        self.assertEqual(aliases["office hue light"], "light.office_hue")
        self.assertNotIn("hall", aliases)
        self.assertEqual(aliases["hall a"], "light.hall_a")

    async def test_a_level_after_the_name_still_matches_the_lamp(self):
        self.fixture.states["light.reading_lamp"] = "off"
        decision = await self.invoke("Turn on the reading lamp at 50 percent",
                                     {"entity_id": "light.reading_lamp", "action": "on", "percent": 50})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.fixture.posts[-1]["brightness_pct"], 50)

    async def test_fifty_percent_sign_is_applied(self):
        decision = await self.invoke("Set the reading lamp to 50%",
                                     {"entity_id": "light.reading_lamp", "action": "set", "percent": 50})
        self.assertEqual(decision.status, "applied")

    async def test_zero_percent_turns_the_lamp_off(self):
        decision = await self.invoke("Set the reading lamp to 0 percent",
                                     {"entity_id": "light.reading_lamp", "action": "set", "percent": 0})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.fixture.writes[-1], "/api/services/light/turn_off")

    async def test_a_refusal_from_home_assistant_is_definite(self):
        respond = self.fixture.respond
        self.fixture.respond = lambda request: httpx.Response(400, json={}) if request.method == "POST" else respond(request)
        decision = await self.invoke("Set the reading lamp to 40 percent",
                                     {"entity_id": "light.reading_lamp", "action": "set", "percent": 40})
        self.assertEqual(decision.data["reason"], "ha_refused")

    async def test_room_brightness_updates_only_the_requested_room(self):
        targets = ("light.kitchen", "light.kitchen_ceiling", "light.kitchen_hue", "light.living_room",
                   "light.reading_lamp")
        result = await self.invoke("Dim the kitchen to 35 percent",
                                   {"entity_id": "light.kitchen", "action": "set", "percent": 35},
                                   targets=targets)
        self.assertEqual(result.status, "applied")
        self.assertCountEqual([body["entity_id"] for body in self.fixture.posts],
                              ["light.kitchen_ceiling", "light.kitchen_hue"])
        self.assertEqual(self.fixture.attributes["light.reading_lamp"]["brightness"], 128)

    async def test_brightness_requires_readback_and_does_not_repeat_the_write(self):
        self.fixture.ignore_write = True
        with patch("biflok.home_control.asyncio.sleep", return_value=None):
            result = await self.invoke("Dim the reading lamp to 20 percent",
                                       {"entity_id": "light.reading_lamp", "action": "set", "percent": 20})
        self.assertEqual((result.status, result.data["reason"]), ("unverified", "state_unconfirmed"))
        self.assertEqual(len(self.fixture.writes), 1)

    async def test_a_group_is_written_for_a_level_but_not_for_the_pilot(self):
        values = {"entity_id": "light.living_room", "action": "set", "relative": "down"}
        applied = await self.invoke("Turn the living room down", dict(values), targets=("light.living_room",))
        self.assertEqual(applied.status, "applied")
        refused = await self.invoke("Turn the living room down", dict(values), targets=("light.living_room",),
                                    policy_alias="light.living_room")
        self.assertEqual(refused.data["reason"], "light_group_forbidden")

    async def test_a_lamp_the_bridge_does_not_share_is_written_from_the_targets(self):
        decision = await self.invoke("Dim the reading lamp to 40 percent",
                                     {"entity_id": "light.reading_lamp", "action": "set", "percent": 40},
                                     snapshot={})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(self.fixture.posts[-1]["brightness_pct"], 40)

    async def test_a_room_sets_every_lamp_and_reports_once(self):
        room = ("light.kitchen", "light.kitchen_ceiling", "light.kitchen_hue")
        decision = await self.invoke("Set the kitchen to maximum brightness",
                                     {"entity_id": "light.kitchen", "action": "set", "level": "max"},
                                     targets=room)
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data["room"], ["light.kitchen_ceiling", "light.kitchen_hue"])
        self.assertEqual([post["entity_id"] for post in self.fixture.posts],
                         ["light.kitchen_ceiling", "light.kitchen_hue"])
        self.assertEqual({post["brightness_pct"] for post in self.fixture.posts}, {100})
        # One answer for the room, from what every lamp showed.
        self.assertEqual((decision.data["name"], decision.data["percent"]), ("Kitchen", 100))

    async def test_a_room_that_is_partly_on_still_sets_the_other_lamps(self):
        room = ("light.kitchen", "light.kitchen_ceiling", "light.kitchen_hue")
        self.fixture.states["light.kitchen_hue"] = "off"
        decision = await self.invoke("Turn the kitchen on",
                                     {"entity_id": "light.kitchen", "action": "on"}, targets=room)
        self.assertEqual(decision.status, "applied")
        # The lamp said to be on is sent the command too: it may have missed the last one (turn 2945).
        self.assertEqual([post["entity_id"] for post in self.fixture.posts],
                         ["light.kitchen_ceiling", "light.kitchen_hue"])

    async def test_a_room_is_not_claimed_when_one_lamp_refuses(self):
        room = ("light.kitchen", "light.kitchen_ceiling", "light.kitchen_hue")
        self.fixture.attributes["light.kitchen_hue"]["supported_color_modes"] = ["brightness"]
        self.policy = {"enabled": True, "mode": "allowlist", "allowlist": list(room)}
        decision = await self.invoke("Make the kitchen red",
                                     {"entity_id": "light.kitchen", "action": "set", "color": "red"},
                                     targets=room)
        self.assertEqual(decision.status, "unverified")
        self.assertEqual(decision.data["reason"], "unsupported")
        self.assertEqual(self.fixture.writes, [])

    async def test_a_power_change_needs_the_request_to_ask_for_it(self):
        decision = await self.invoke("What is the weather tomorrow",
                                     {"entity_id": "light.reading_lamp", "action": "on"})
        self.assertEqual(decision.data["reason"], "explicit_command_required")
        self.assertEqual(self.fixture.writes, [])

    def living_room(self):
        """The real living room: a group named like a lamp, and a lamp numbered after it (turns 739-752)."""
        lamp = {"brightness": 254, "supported_color_modes": ["brightness"]}
        rows = {
            "light.living_room_floor_lamp_2": ("Living room floor lamp 2", dict(lamp)),
            "light.wesley": ("Wesley", dict(lamp)),
            "light.living_room_ceiling": ("Living room ceiling", dict(lamp)),
            "light.livingroomfloor": ("Living room floor lamp", {**lamp, "entity_id": [
                "light.living_room_floor_lamp_2", "light.wesley", "light.living_room_ceiling"]}),
            "light.badevaerelse": ("Bathroom light", dict(lamp)),
        }
        for entity, (name, attributes) in rows.items():
            self.fixture.names[entity] = name
            self.fixture.states[entity] = "on"
            self.fixture.attributes[entity] = attributes
        self.extra_state = {
            "home_light_groups": {"light.livingroomfloor": (
                "light.living_room_floor_lamp_2", "light.wesley", "light.living_room_ceiling")},
            "home_light_aliases": {"Living room floor lamp": "light.livingroomfloor"},
            "home_light_areas": {entity: "Living Room" for entity in rows if entity != "light.badevaerelse"},
        }
        return tuple(rows)

    async def test_a_lamp_named_like_a_group_is_the_lamp_not_the_group(self):
        # Turn 739: the group "Living room floor lamp" switched the ceiling and Wesley along.
        targets = self.living_room()
        text = "Turn on the living room floor lamp at 50%."
        group, lamp = await self.invoke_all(text, [
            {"entity_id": "light.livingroomfloor", "action": "set", "percent": 50},
            {"entity_id": "light.living_room_floor_lamp_2", "action": "set", "percent": 50},
        ], targets=targets)
        # Turn 1185: the group named for its one lamp writes that lamp, never the group.
        self.assertEqual(group.status, "applied")
        self.assertEqual(lamp.status, "applied")
        self.assertEqual({post["entity_id"] for post in self.fixture.posts}, {"light.living_room_floor_lamp_2"})

    async def test_turn_1185_a_level_on_the_group_name_is_the_lamp(self):
        targets = self.living_room()
        decision = await self.invoke("Set the living room floor lamp to 20% please.",
                                     {"entity_id": "light.livingroomfloor", "action": "set", "percent": 20},
                                     targets=targets)
        self.assertEqual(decision.status, "applied")
        self.assertEqual({post["entity_id"] for post in self.fixture.posts}, {"light.living_room_floor_lamp_2"})

    async def test_spoken_filler_still_reads_as_a_command(self):
        # Turn 767: "go ahead and, uh," made a plain off read as no command at all.
        targets = self.living_room()
        for text in ("Please go ahead and, uh, turn off the bathroom light.",
                     "Um, just turn off the bathroom light now"):
            with self.subTest(text=text):
                self.fixture.states["light.badevaerelse"] = "on"
                decision = await self.invoke(text, {"entity_id": "light.badevaerelse", "action": "off"},
                                             targets=targets)
                self.assertEqual(decision.status, "applied")

    async def test_as_well_is_not_part_of_the_lamp_name(self):
        # Turn 742: the target read "Wesley as well".
        targets = self.living_room()
        decision = await self.invoke("Please turn off Wesley as well.",
                                     {"entity_id": "light.wesley", "action": "off"}, targets=targets)
        self.assertEqual(decision.status, "applied")

    async def test_a_misheard_name_still_finds_its_lamp(self):
        # Turn 741: speech to text wrote "Wisley" for Wesley.
        targets = self.living_room()
        ceiling, wesley = await self.invoke_all("Turn off the ceiling light and Wisley.", [
            {"entity_id": "light.living_room_ceiling", "action": "off"},
            {"entity_id": "light.wesley", "action": "off"},
        ], targets=targets)
        self.assertEqual((ceiling.status, wesley.status), ("applied", "applied"))
        # A different word of the same length is still a different lamp.
        self.fixture.states["light.wesley"] = "on"
        other = await self.invoke("Turn off the walker.", {"entity_id": "light.wesley", "action": "off"},
                                  targets=targets)
        self.assertEqual(other.data["reason"], "requested_target_mismatch")

    def test_all_the_lights_in_a_room_is_a_room_sweep(self):
        # Turn 752.
        self.assertEqual(home_control.room_sweep("Turn on all the lights in the living room"),
                         home_control.RoomSweep("on", "living room"))
        self.assertEqual(home_control.room_sweep("switch off all of the lamps in my office please"),
                         home_control.RoomSweep("off", "office"))

    async def test_a_room_sweep_with_the_room_after_the_lights_switches_its_lamps(self):
        targets = self.living_room()
        decision = await self.invoke("Turn on all the lights in the living room",
                                     {"entity_id": "light.wesley", "action": "on"}, targets=targets)
        self.assertEqual(decision.status, "applied")

    async def test_a_room_then_one_lamp_runs_both_clauses(self):
        # Turn 526: both clauses were refused as asking for nothing.
        targets = self.living_room()
        self.fixture.states["light.wesley"] = "off"
        on, off = await self.invoke_all(
            "Lets turn on all the living room lights and then turn off the living room ceiling light", [
                {"entity_id": "light.wesley", "action": "on"},
                {"entity_id": "light.living_room_ceiling", "action": "off"},
            ], targets=targets)
        self.assertEqual((on.status, off.status), ("applied", "applied"))

    def test_tidy_drops_filler_but_keeps_the_command(self):
        for spoken, tidied in (
            ("Please go ahead and, uh, turn off the bathroom light.", "Please turn off the bathroom light."),
            ("Please turn off Wesley as well.", "Please turn off Wesley."),
            ("turn on the hall light too", "turn on the hall light"),
            ("Turn on the TV, um, now please", "Turn on the TV please"),
        ):
            with self.subTest(spoken=spoken):
                self.assertEqual(home_control.tidy(spoken), tidied)


class NameTieTests(unittest.TestCase):
    E = home_control.Entity

    def test_an_unreachable_twin_is_skipped(self):
        found, problem = home_control.find_entity("office light", [
            self.E("light.office", "Office light", "on", ("light.office_ceiling",)),
            self.E("light.office_light", "Office light", "unavailable"),
        ])
        self.assertEqual((found.id, problem), ("light.office", None))

    def test_a_group_of_the_others_wins(self):
        found, _ = home_control.find_entity("Office light", [
            self.E("light.office", "Office light", "on", ("light.desk", "light.office_ceiling")),
            self.E("light.office_ceiling", "Office light", "on"),
        ])
        self.assertEqual(found.id, "light.office")

    def test_two_live_unrelated_twins_stay_ambiguous(self):
        found, problem = home_control.find_entity("Office light", [
            self.E("light.office", "Office light", "on"), self.E("switch.office", "Office light", "off"),
        ])
        self.assertIsNone(found)
        self.assertIn("More than one entity", problem)

    def test_the_device_wins_over_the_automation_named_after_it(self):
        # Turn 610: "the kitchen light" was both light.kitchen and automation.kitchen_light.
        found, problem = home_control.find_entity("the kitchen light", [
            self.E("automation.kitchen_light", "Kitchen light", "on"), self.E("light.kitchen", "Kitchen light", "off"),
        ])
        self.assertEqual((found.id, problem), ("light.kitchen", None))

class FixtureLampTests(unittest.IsolatedAsyncioTestCase):
    """The shared replay fixtures describe a room of two lamps, one of them white."""

    async def test_a_room_command_names_the_group_and_reaches_the_fixture(self):
        result = await replay(ReplayRequest(utterance="Set the room to maximum brightness", role="adult",
                                            allow_writes=True))
        self.assertEqual(result.route.candidate.target, ROOM)
        self.assertEqual([decision.status for decision in result.decisions], ["applied"])
        self.assertEqual(result.provider_writes, 1)

    def test_a_room_names_only_the_lamps_it_may_write(self):
        attributes = LIGHT_ROWS[ROOM]
        self.assertEqual(attributes["entity_id"], list(MEMBERS))
        allowed = HomeControlSettings(enabled=True, mode="allowlist", allowlist=list(MEMBERS))
        self.assertEqual(home_control.room_lights(attributes, [*MEMBERS, ROOM], allowed), list(MEMBERS))
        self.assertEqual(home_control.room_lights(attributes, [ROOM], allowed), [])
        blocked = HomeControlSettings(enabled=True, mode="blocklist", blocklist=[LAMP])
        self.assertEqual(home_control.room_lights(attributes, [*MEMBERS, ROOM], blocked), [])

    def test_each_fixture_lamp_reads_as_what_it_can_show(self):
        _, colourful = lights.read({"state": "on", "attributes": LIGHT_ROWS[LIGHT]})
        self.assertTrue(colourful.color)
        white, white_limits = lights.read({"state": "on", "attributes": LIGHT_ROWS[LAMP]})
        self.assertEqual((white.kelvin, white.percent), (2700, 50))
        self.assertFalse(white_limits.color)
        self.assertTrue(white_limits.temperature)
        self.assertEqual(lights.unsupported(lights.Change(color="red"), white_limits), {"color"})
        self.assertEqual(lights.offer(white_limits), "warm and dim")

    def test_the_white_fixture_lamp_steps_to_its_warm_end(self):
        _, white = lights.read({"state": "on", "attributes": LIGHT_ROWS[LAMP]})
        warmer = lights.resolve(lights.Change(warmth_step="warmer"), lights.State(True, 50), white)
        self.assertEqual(warmer.kelvin, 2202)
        self.assertEqual(lights.warmth_word(warmer.kelvin), "candlelight")
        self.assertEqual(lights.warmth_word(LIGHT_ROWS[LAMP]["color_temp_kelvin"]), "warm white")


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class HomeControlConsoleTests(unittest.IsolatedAsyncioTestCase):
    async def test_console_modes_and_write_boundary(self):
        fixture = Fixture()
        engine = create_async_engine(db.database_url())
        author = f"control-fixture-{uuid4()}"
        self.addAsyncCleanup(engine.dispose)

        async def cleanup():
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM settings WHERE key = 'home_assistant'"))
                await connection.execute(text("DELETE FROM settings_revisions WHERE author = :author"), {"author": author})

        self.addAsyncCleanup(cleanup)
        await cleanup()
        app = create_app()
        app.state.db = engine
        app.state.secret_box = SecretBox(Fernet.generate_key().decode())
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        user = {"username": author, "role": "viewer"}
        app.dependency_overrides[auth.session_user] = lambda: user
        url = "https://ha.example"
        connection = await save_home_assistant(engine, author, url=url, token="fixture", box=app.state.secret_box)
        policy = {"enabled": True, "mode": "allowlist", "allowlist": ["light.reading_lamp"],
                  "blocklist": ["switch.coffee"], "connection_revision": connection["updated_at"]}
        path = "/admin/api/settings/home-assistant/control"
        message = {"text": "Hey, turn off the reading lamp please."}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.example",
            headers={"Authorization": "Bearer fixture"},
        ) as api:
            with patch("biflok.home_control.client_for", side_effect=lambda config: httpx.AsyncClient(
                base_url=config.url, transport=httpx.MockTransport(fixture.respond),
            )):
                self.assertEqual((await api.put(path, json=policy)).status_code, 403)
                user["role"] = "admin"
                disabled = await api.post("/admin/api/test", json=message)
                self.assertIn("unavailable", disabled.json()["reply"]["text"])
                self.assertFalse(fixture.calls)
                initial = await api.get("/admin/api/settings/home-assistant/entities")
                self.assertIn({"id": "light.reading_lamp", "name": "Reading Lamp"}, initial.json()["entities"])
                enabled = await api.put(path, json=policy)
                self.assertEqual(enabled.status_code, 200)
                self.assertEqual((await api.put(path, json=policy)).status_code, 409)
                self.assertFalse(fixture.writes)

                preview = await api.post("/admin/api/assistant-designer/preview",
                                         json={**message, "name": "Preview", "system_prompt": "Speak briefly."})
                self.assertIn("unavailable", preview.json()["text"])
                self.assertFalse(fixture.writes)
                # Home Assistant callers control devices; only the saved policy limits them.
                api_reply = await api.post("/v1/converse", json=message)
                self.assertEqual(api_reply.json()["text"], "Reading Lamp is off.")
                written = len(fixture.writes)
                denied = await api.post("/admin/api/test", json={"text": "Turn off Coffee"})
                self.assertIn("don't allow", denied.json()["reply"]["text"])
                self.assertEqual(len(fixture.writes), written)
                reply = await api.post("/admin/api/test", json=message)
                self.assertEqual(reply.json()["reply"]["text"], "Reading Lamp is off.")

                blocked = await api.put(path, json={**policy, "mode": "blocklist",
                                                     "connection_revision": enabled.json()["connection_revision"]})
                self.assertEqual(blocked.status_code, 200)
                denied = await api.post("/admin/api/test", json={"text": "Turn off Coffee"})
                self.assertIn("don't allow", denied.json()["reply"]["text"])
                reply = await api.post("/admin/api/test", json={"text": "Close Blinds"})
                self.assertEqual(reply.json()["reply"]["text"], "Blinds is closed.")

                unrestricted = await api.put(path, json={**policy, "mode": "all",
                                                          "connection_revision": blocked.json()["connection_revision"]})
                self.assertEqual(unrestricted.status_code, 200)
                self.assertEqual(unrestricted.json()["allowlist"], ["light.reading_lamp"])
                reply = await api.post("/admin/api/test", json={"text": "Turn off switch.coffee"})
                self.assertEqual(reply.json()["reply"]["text"], "Coffee is off.")
                await save_home_assistant(engine, author, url=url, token="replacement", box=app.state.secret_box)
                disabled = await api.post("/admin/api/test", json=message)
                self.assertIn("unavailable", disabled.json()["reply"]["text"])
                self.assertEqual(len(fixture.writes), 4)


class MixedCommandTests(unittest.TestCase):
    def test_only_one_independent_command_is_dispatched(self):
        result = home_control.mixed_request("Turn off the light and tell me about the weather")
        self.assertEqual(result, ([home_control.Command("off", "the light")], "tell me about the weather"))
        for message in (
            "Turn off the light. Then turn on the coffee machine.",
            "Turn off the light and fan. Tell me the weather.",
            "Turn off the light. What if it is raining?",
            "If nobody is there, turn off the light. What is the weather?",
            'Do not say "turn off the light". What is the weather?',
        ):
            with self.subTest(message=message):
                self.assertIsNone(home_control.mixed_request(message))


def test_spoken_names_ignore_apostrophes_and_punctuation():
    from biflok.home_control import Entity, find_entity
    candidates = [Entity("light.kids_room", "Kids room light"), Entity("light.office_ceiling", "Office ceiling")]
    for spoken in ("the kids' room light", "kid's room light", "Kids room light.", "kids  room light"):
        entity, problem = find_entity(spoken.removesuffix("."), candidates)
        assert (entity, problem) == (candidates[0], None), spoken
    assert find_entity("kids room lamp", candidates)[0] is None


class HelperTests(unittest.TestCase):
    """Turns 1413 and 1913: "Turn on the TV" flipped input_boolean.tv and said the TV was on."""

    E = home_control.Entity

    def test_a_spoken_name_never_reaches_a_helper(self):
        for helper in ("input_boolean.tv", "input_select.tv", "input_number.tv", "input_text.tv",
                       "input_button.tv", "counter.tv", "timer.tv"):
            with self.subTest(helper=helper):
                found, problem = home_control.find_entity("the TV", [self.E(helper, "TV", "off")])
                self.assertIsNone(found)
                self.assertEqual(problem, "I couldn't find that entity in Home Assistant.")

    def test_the_device_beside_the_helper_still_answers(self):
        found, problem = home_control.find_entity("the TV", [
            self.E("input_boolean.tv", "TV", "off"), self.E("media_player.tv", "TV", "off")])
        self.assertEqual((found.id, problem), ("media_player.tv", None))

    def test_a_helper_named_by_its_entity_id_still_answers(self):
        commands = home_control.light_commands("turn on input_boolean.tv")
        self.assertEqual(commands, [home_control.Command("on", "input_boolean.tv")])
        found, problem = home_control.find_entity(commands[0].target, [self.E("input_boolean.tv", "TV", "off")])
        self.assertEqual((found.id, problem), ("input_boolean.tv", None))


def said(role, content, seconds_ago=None):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    sent = None if seconds_ago is None else datetime.now(UTC) - timedelta(seconds=seconds_ago)
    return SimpleNamespace(role=role, content=content, sent_at=sent)


PARTY_MODE = (
    "All fine. Mila and Pia are home, everything's warm — 22 to 23 degrees across the rooms — doors and "
    "windows all shut. Michael Bublé is doing his Christmas shift, so that's covered.\n\nOne thing though: every "
    "light in the house is on, full brightness — including the office and bedroom. Someone's left the house in "
    "party mode. Want me to shut them down?"
)


class HouseRequestTests(unittest.TestCase):
    def test_turn_1412_it_is_the_tv_the_speaker_settled_on(self):
        history = [said("user", "Turn off the. No, wait. Never mind. TV? Maybe TV?", 18),
                   said("assistant", "Nothing's changed then — TV's still on, nothing to do.", 15)]
        resolved = home_control.house_request("Turn it off.", history)
        self.assertTrue(resolved.startswith("Turn off "))
        self.assertIn("tv", resolved.casefold())
        self.assertNotIn(" on", resolved.casefold())

    def test_turn_2170_it_is_the_ceiling_named_just_before(self):
        history = [said("user", "Turn off the kids room ceiling though"),
                   said("assistant", "Looks like I said it was off before, but the house is reading it still at "
                                     "full brightness.")]
        self.assertEqual(home_control.house_request("Please turn it off then.", history),
                         "Turn off the kids room ceiling")

    def test_a_question_then_turn_it_off_names_only_the_thing_asked_about(self):
        history = [said("user", "is the TV on?"), said("assistant", "Yes, it is.")]
        self.assertEqual(home_control.house_request("Turn it off", history), "Turn off the TV")

    def test_pronoun_commands_said_other_ways(self):
        history = [said("user", "Turn on the kitchen light"), said("assistant", "Kitchen light is on.")]
        for spoken, expected in (
            ("turn it off", "Turn off the kitchen light"),
            ("Switch that off please.", "Turn off the kitchen light"),
            ("turn off it", "Turn off the kitchen light"),
            ("shut it down", "Turn off the kitchen light"),
            ("turn it back on", "Turn on the kitchen light"),
        ):
            with self.subTest(spoken=spoken):
                self.assertEqual(home_control.house_request(spoken, history), expected)
        # "Turn it down" asks for less light, not darkness.
        self.assertEqual(home_control.house_request("turn it down", history), "turn it down")

    def test_turn_1551_yes_please_accepts_the_offer_to_switch_every_light_off(self):
        history = [said("user", "how is everything at home?"), said("assistant", PARTY_MODE)]
        resolved = home_control.house_request("yes please", history)
        self.assertEqual(resolved, "Turn off every light")
        self.assertEqual(home_control.sweep_request(resolved), ("off", None))
        for spoken in ("Yes.", "sure", "Go ahead", "please do", "yeah, do it"):
            with self.subTest(spoken=spoken):
                self.assertEqual(home_control.house_request(spoken, history), "Turn off every light")

    def test_an_offer_with_its_own_target_names_it(self):
        history = [said("assistant", "The hall light is still on. Would you like me to turn off the hall light?")]
        self.assertEqual(home_control.house_request("yes", history), "Turn off the hall light")
        offered = [said("assistant", "The office lamp is on. Shall I switch it off?")]
        self.assertEqual(home_control.house_request("yes", offered), "Turn off the office lamp")
        # Without history the reply sent beside the turn is the offer only with the time it was said.
        now = datetime.now(UTC)
        self.assertEqual(home_control.house_request("yes please", [], previous_reply=PARTY_MODE,
                                                    previous_reply_at=now - timedelta(seconds=20), now=now),
                         "Turn off every light")

    def test_a_bare_previous_reply_with_no_time_is_no_offer(self):
        # A caller's copy of a reply could be any age: "yes please" switches nothing from it.
        self.assertEqual(home_control.house_request("yes please", [], previous_reply=PARTY_MODE), "yes please")
        now = datetime.now(UTC)
        self.assertEqual(home_control.house_request("yes please", [], previous_reply=PARTY_MODE,
                                                    previous_reply_at=now - timedelta(seconds=90), now=now),
                         "yes please")

    def test_turn_it_off_never_makes_a_target_of_an_unrelated_line(self):
        for earlier in ("play some jazz in the kitchen", "Set a timer for 10 minutes", "open the garage door"):
            with self.subTest(earlier=earlier):
                history = [said("user", earlier), said("assistant", "Done.")]
                self.assertEqual(home_control.house_request("turn it off", history), "turn it off")
        asked = [said("user", "are the kitchen lights still on?"), said("assistant", "Yes.")]
        self.assertEqual(home_control.house_request("turn them off", asked), "Turn off the kitchen lights")

    def test_nothing_is_resolved_without_a_conversation_to_read(self):
        self.assertEqual(home_control.house_request("Turn it off.", []), "Turn it off.")
        self.assertEqual(home_control.house_request("yes please", []), "yes please")

    def test_an_old_request_or_offer_is_no_reference(self):
        old = [said("user", "Turn on the kitchen light", 600), said("assistant", "Kitchen light is on.", 598)]
        self.assertEqual(home_control.house_request("Turn it off.", old), "Turn it off.")
        stale = [said("user", "how is everything at home?", 200), said("assistant", PARTY_MODE, 90)]
        self.assertEqual(home_control.house_request("yes please", stale), "yes please")

    def test_thanks_is_no_acceptance_and_a_question_is_no_offer(self):
        history = [said("user", "how is everything at home?"), said("assistant", PARTY_MODE)]
        self.assertEqual(home_control.house_request("yeah thanks", history), "yeah thanks")
        self.assertEqual(home_control.house_request("ok", history), "ok")
        asked = [said("user", "how is everything at home?"),
                 said("assistant", "Every light in the house is on. Did you leave them on for a party?")]
        self.assertEqual(home_control.house_request("yes", asked), "yes")
        # The offer must be the last thing said.
        later = [said("assistant", PARTY_MODE), said("user", "what's the weather"), said("assistant", "Sunny.")]
        self.assertEqual(home_control.house_request("yes please", later), "yes please")

    def test_an_explicit_command_is_judged_as_said(self):
        history = [said("user", "Turn on the kitchen light"), said("assistant", "Kitchen light is on.")]
        self.assertEqual(home_control.house_request("Turn off the hall light", history), "Turn off the hall light")
        self.assertEqual(home_control.house_request("do it again", history), "Turn on the kitchen light")
        self.assertEqual(home_control.house_request("do it again", history, recall=()), "do it again")


class FillerAndClauseTests(unittest.TestCase):
    def test_turns_2169_and_2170_trailing_words_are_no_part_of_the_target(self):
        self.assertEqual(home_control.light_commands("Turn off the kids room ceiling though"),
                         [home_control.Command("off", "the kids room ceiling")])
        for spoken in ("Turn on the hall light then", "Turn on the hall light anyway.",
                       "Turn on the hall light instead"):
            with self.subTest(spoken=spoken):
                self.assertEqual(home_control.light_commands(spoken),
                                 [home_control.Command("on", "the hall light")])

    def test_a_level_after_an_on_or_off_is_a_second_clause_not_a_second_lamp(self):
        for spoken in ("Turn off the TV and also set the kids' nightlight to 20%.",
                     "Turn off the light in the kids room and then set the night light in the kids room to 20% "
                     "brightness.",
                     "Turn on the hall light and make it warm"):
            with self.subTest(spoken=spoken):
                self.assertEqual(home_control.light_commands(spoken), [])
                self.assertEqual(home_control.light_sequence(spoken), [])
        self.assertEqual(home_control.compound_parts("Turn off the TV and also set the kids' nightlight to 20%."),
                         ["Turn off the TV", "set the kids' nightlight to 20%"])
        self.assertIsNone(home_control.compound_parts("Turn off the TV if nobody is watching and set the lamp to 20%"))
        self.assertIsNone(home_control.compound_parts("Turn off the TV"))
        # One verb for two lamps is still one clause.
        self.assertEqual(home_control.light_sequence("turn on the floor lamp and Lord Hugo"),
                         [home_control.Command("on", "the floor lamp"), home_control.Command("on", "Lord Hugo")])

    def test_turn_2168_each_clause_finds_its_own_lamp(self):
        from types import SimpleNamespace
        state = SimpleNamespace(
            home_light_aliases={"kids room ceiling light": "light.kids_room_ceiling",
                                "kids night light": "light.kids_night_light"},
            home_light_areas={"light.kids_room_ceiling": "Kids room", "light.kids_night_light": "Kids room"},
            home_light_groups={})
        targets = ["light.kids_room_ceiling", "light.kids_night_light", "light.office"]
        parts = home_control.compound_parts(
            "Turn off the light in the kids room and then set the night light in the kids room to 20% brightness.")
        clauses = [home_control.light_clause(part) for part in parts]
        self.assertEqual([(clause.action, clause.percent) for clause in clauses], [("off", None), ("on", 20.0)])
        self.assertEqual(home_control.clause_lamps(state, clauses, targets),
                         ["light.kids_room_ceiling", "light.kids_night_light"])
        nightlight = home_control.light_clause("set the kids' nightlight to 20%")
        self.assertEqual(home_control.clause_lamps(state, [nightlight], targets), ["light.kids_night_light"])
        # "The kids room light" alone is two lamps: the model asks which.
        self.assertIsNone(home_control.clause_lamps(state, clauses[:1], targets))
        self.assertIsNone(home_control.clause_lamps(state, [home_control.light_clause("turn off the sauna")],
                                                    targets))
