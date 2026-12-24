"""Exercise keyword scoping and the guarded light adapter with isolated fixtures."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from biflok import home_control, pipeline
from biflok.bridge import BridgeCache, EntityState
from biflok.config import Backend, SatelliteLightPilot, Settings
from biflok.conversation import Turn, TurnTrace, direct_reply, split_reply
from biflok.home_control import LightControlArguments
from biflok.identity import Principal
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.settings_store import HomeAssistantSettings
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Approvals
from biflok.tools.registry import Tool, ToolOutput
from biflok.tools.weather import weather_tool

# One or more ways a person actually asks for each tool, as spoken in the house.
KEYWORD_CORPUS = {
    "mail.search": ("how many invoices are in my mailbox for the last year?", "any email from the bank",
                    "check my inbox", "anything new in my mailbox", "what newsletters arrived today",
                    "read the last message from mom", "any unread mail", "e-mails from the school",
                    "check my spam folder", "any letters from the bank"),
    "lists.show": ("what's on my shopping list", "add milk to my list", "put eggs on the shopping list",
                   "what's left on my to-do list", "what groceries do we need", "add bread to the checklist",
                   "what's on my supermarket list"),
    "calendar.agenda": ("what's on my calendar today", "when is my next meeting", "am i free tomorrow",
                        "what's on this week", "any birthdays this month", "what's coming up",
                        "check my diary", "what's next on the calendar"),
    "reminders.create": ("remind me to call mom at five", "set a reminder for the bins",
                         "don't let me forget to water the plants", "remind me every morning",
                         "don't forget the laundry", "remember to take the pills"),
    "timers.start": ("set a timer for ten minutes", "set an alarm for six am", "wake me up at seven",
                     "start a stopwatch", "set a kitchen timer"),
    "timers.list": ("how much time is left on the timer", "how long left", "how long is left"),
    "watches.create": ("keep an eye on flights to paris", "tell me when the price drops",
                       "monitor the shop for restocks", "alert me if a new listing appears",
                       "notify me if the report comes out", "notify me about price drops",
                       "follow the listing"),
    "weather": ("what's the weather like", "will it rain tomorrow", "do i need an umbrella",
                "what time is sunset", "is it windy outside", "is it raining", "is it cold outside"),
    "web_search": ("search the web for sous vide times", "google the best pizza in copenhagen",
                   "look up the train timetable", "find out how tall the eiffel tower is",
                   "how do i poach an egg", "who is the prime minister", "find the nearest pharmacy"),
    "calculator.evaluate": ("what's 12 times 7", "calculate 15 percent of 80", "divide 40 by 8",
                            "what's the square root of 81", "what is 20 percent of 300", "what is 4 + 5",
                            "what's 3 plus 5", "subtract 4 from 10", "add 20 and 30", "what's 15% of 80"),
    "date.calculate": ("what day is it today", "what's the date", "what time is it in new york",
                       "how many days until christmas", "what's the time", "how many weeks until june",
                       "how long ago was 1999", "which day is june 1"),
    "recipes.scale": ("scale this recipe for five", "double this recipe", "can we make this for five?",
                      "skalér opskriften til fem"),
    "units.convert": ("convert 10 kilos to pounds", "how many grams in a pound",
                      "how many cups in a liter", "convert 72 fahrenheit to celsius",
                      "how many kg in a stone", "convert 5 ft to cm"),
    "news.headlines": ("what's the news", "top headlines", "what's happening in the world",
                       "breaking news about the election", "latest news", "world news"),
    "packages.track": ("where is my package", "track my parcel", "any deliveries today",
                       "has my shipment arrived", "where is my dhl parcel", "where is my order",
                       "is anything arriving today"),
    "music.play": ("play some jazz", "put on some music", "next song"),
    "music.control": ("pause the music", "turn it up", "louder please", "stop the music", "pause", "skip",
                      "turn off the music", "make it softer"),
    "music.now_playing": ("what's playing", "what song is this"),
    "memory.remember": ("remember that the wifi password is in the drawer",
                        "make a note that the plumber comes tuesday",
                        "jot down that the key is under the mat"),
    "memory.forget": ("forget what i said about the car", "delete the memory about the car",
                      "please delete that memory", "that memory is wrong, delete it"),
    "memory.recall": ("what do you remember about my car", "what did i tell you about the car",
                      "what do you know about my car"),
    "messaging.broadcast": ("tell everyone dinner is ready", "announce that the car is leaving",
                            "say it in all rooms", "message everyone that dinner is ready"),
    "web.fetch": ("read this article https://example.com/story", "read the article",
                  "what does this page say https://example.com", "read the page", "go to https://example.com"),
    "browser.open": ("open the site https://example.com", "browse to the shop",
                     "check the link https://example.com", "open it in the browser"),
    "preferences.set": ("i prefer tea over coffee", "i'd prefer shorter answers"),
    "profile.update": ("call me hugo", "answer shorter", "my name is hugo"),
    "ha.state": ("is the office light on", "what's the temperature in the office",
                 "is the back door open", "are any windows open", "is the garage locked",
                 "is the radiator on"),
    "ha.history": ("when did the back door last open", "when was the window last closed",
                   "history of the front door"),
    "ha.find": ("which sensors are in the kitchen", "what devices are in the office",
                "where is the sensor in the garage"),
}


class KeywordTests(unittest.IsolatedAsyncioTestCase):
    async def test_mixed_keywords_offer_both_tools_without_unrelated_schemas(self):
        async with httpx.AsyncClient() as client:
            weather = weather_tool(client, "Copenhagen", "en", "metric", "fixture")
            state = self.state(client)
            turn = Turn(text="Turn off the office light and check the CLIMATE.", user_id="allowed", bridge_id="fixture")
            turn._principal = Principal("fixture", "verified", "ha_user", kind="adult")
            runtime = pipeline.runtime_for(state, turn, weather=weather, request_text=turn.text)
            self.assertEqual(set(runtime.registry.tools), {"ha.state", "light_control", "weather"})
            runtime = pipeline.runtime_for(state, turn, weather=weather, request_text="Enlightened about climateology.")
            self.assertEqual(runtime.registry.tools, {})
            anonymous = turn.model_copy(update={"user_id": None})
            anonymous._principal = Principal(None, "unknown", "none")
            runtime = pipeline.runtime_for(state, anonymous, request_text=turn.text)
            # Test phase: any Home Assistant caller may use light control; the saved policy limits it.
            self.assertIn("light_control", runtime.registry.tools)

    async def test_light_write_requires_matching_explicit_request_and_saved_policy(self):
        calls = []
        light_state = "on"
        policy = {"enabled": True, "mode": "blocklist", "blocklist": []}

        @asynccontextmanager
        async def transaction():
            yield SimpleNamespace(scalar=AsyncMock(return_value={"control": policy}))

        def respond(request):
            nonlocal light_state
            calls.append((request.method, request.url.path))
            if request.method == "POST":
                light_state = "off"
            return httpx.Response(200, json={"state": light_state, "attributes": {"friendly_name": "Office Light"}})

        connection = HomeAssistantSettings(url="https://fixture.test", token="fixture")
        with (
            patch("biflok.home_control.home_assistant_from_value", return_value=connection),
            patch("biflok.home_control.client_for", side_effect=lambda settings: httpx.AsyncClient(
                base_url="https://fixture.test", transport=httpx.MockTransport(respond),
            )),
        ):
            state = self.state(None)
            state.db = SimpleNamespace(begin=transaction)
            turn = Turn(text="Please turn off the office light.", user_id="allowed", bridge_id="fixture")
            turn._principal = Principal("fixture", "verified", "ha_user", kind="adult")
            ledger = MemoryLedger()
            runtime = pipeline.runtime_for(state, turn, ledger, request_text=turn.text)
            context = pipeline.turn_context(state, turn)
            args = {"entity_id": "light.office", "action": "off"}
            wrong = await runtime.executor.invoke("light_control", {**args, "action": "on"}, context, runtime.budget)
            self.assertEqual(wrong.data["reason"], "explicit_command_required")
            self.assertFalse(calls)
            applied = await runtime.executor.invoke("light_control", args, context, runtime.budget)
            self.assertEqual(applied.status, "applied")
            duplicate = await runtime.executor.invoke("light_control", args, context, runtime.budget)
            self.assertEqual(duplicate.status, "duplicate")
            self.assertEqual(calls, [
                ("GET", "/api/states/light.office"), ("POST", "/api/services/light/turn_off"),
                ("GET", "/api/states/light.office"),
            ])
            policy["blocklist"] = ["light.office"]
            next_turn = Turn(text=turn.text, user_id=turn.user_id, bridge_id=turn.bridge_id)
            next_turn._principal = turn._principal
            denied = await runtime.executor.invoke("light_control", args, pipeline.turn_context(state, next_turn), runtime.budget)
            self.assertEqual(denied.data["reason"], "target_forbidden")
            self.assertEqual(len(calls), 3)

    async def test_pilot_only_dispatches_from_the_configured_satellite_and_device(self):
        state = self.state(None)
        state.settings.tools_enabled = False
        state.settings.satellite_light_pilot = SatelliteLightPilot(
            satellite_id="assist_satellite.office", device_id="office", target="light.office_ceiling",
            policy_alias="light.office",
        )
        turn = Turn(text="Please turn off the office light for me.", satellite_id="assist_satellite.office",
                    device_id="office", agent_id="conversation.biflok")
        trace = TurnTrace(retain_messages=True)
        with (
            patch("biflok.pipeline.PostgresLedger", return_value=MemoryLedger()),
            patch("biflok.home_control.light_tool") as bind,
        ):
            self.assertIsNone(await pipeline.satellite_light_reply(
                state, turn.model_copy(update={"device_id": "other"}), trace,
            ))
            self.assertIsNone(await pipeline.satellite_light_reply(
                state, turn.model_copy(update={"text": "Turn off the kitchen light."}), trace,
            ))
            bind.assert_not_called()
            handler = AsyncMock(return_value=ToolOutput({"state": "off"}, verified=True))
            bind.return_value = Tool("light_control", "Fixture", LightControlArguments, handler, "write",
                                     target_field="entity_id")
            reply = await pipeline.satellite_light_reply(state, turn, trace)
            self.assertEqual(reply, "The office light is off.")
            self.assertEqual(handler.call_args.args[0].entity_id, "light.office_ceiling")
            self.assertEqual(bind.call_args.kwargs["policy_alias"], "light.office")
            self.assertEqual(trace.spans[-1]["outcome"], "applied")

    async def test_inactive_rooms_request_applies_only_the_explicit_pilot_light(self):
        state = self.state(None)
        state.settings.satellite_light_pilot = SatelliteLightPilot(
            satellite_id="assist_satellite.office", device_id="office", target="light.office_ceiling",
            policy_alias="light.office",
        )
        turn = Turn(text="Yes. Please turn off lights in rooms that have no movement, "
                         "and also turn on the office light.", satellite_id="assist_satellite.office",
                    device_id="office", agent_id="conversation.biflok")
        with patch("biflok.home_control.reply", new_callable=AsyncMock) as control:
            control.return_value = "The office light is on."
            reply = await direct_reply(turn, state, TurnTrace(), False)
            self.assertEqual(control.await_args.args[1][0].target, "the office light")
            self.assertIn("The office light is on.", reply)
            self.assertIn("can't switch off lights based on room movement", reply)
            control.reset_mock()
            conditional = turn.model_copy(update={"text": turn.text.rstrip(".") + " if it is dark."})
            await direct_reply(conditional, state, TurnTrace(), False)
            control.assert_not_awaited()

    async def test_a_device_the_pilot_cannot_place_goes_to_the_model(self):
        """Turn #490: "couldn't find that entity" was spoken instead of letting the model try."""
        state = self.state(None)
        state.settings.satellite_light_pilot = SatelliteLightPilot(
            satellite_id="assist_satellite.office", device_id="office", target="light.office_ceiling",
            policy_alias="light.office",
        )
        turn = Turn(text="Turn on the reading nook.", satellite_id="assist_satellite.office",
                    device_id="office", agent_id="conversation.biflok")
        trace = TurnTrace()
        with (
            patch("biflok.home_control.reply", new_callable=AsyncMock) as control,
            patch("biflok.conversation.fast_path.respond", new_callable=AsyncMock) as fast,
        ):
            control.return_value = home_control.Unresolved("I couldn't find that entity in Home Assistant.")
            fast.return_value = None
            reply = await direct_reply(turn, state, trace, True)
        self.assertIsInstance(reply, home_control.Unresolved)
        self.assertEqual(trace.spans[-1]["outcome"], "deferred")

    async def test_a_personal_request_is_refused_in_words_not_by_the_model(self):
        """Turn #311: with no person, the model claimed the calendar delete did not exist."""
        async with httpx.AsyncClient() as client:
            state = self.state(client)
            turn = Turn(text="Please delete the test event from my calendar",
                        satellite_id="assist_satellite.office")
            turn._principal = Principal(None, "household", "satellite", reasons=("no mapped identity",))
            # A fixed sentence comes back, so no model round and no invented refusal.
            reply = await direct_reply(turn, state, TurnTrace(), False)
            self.assertEqual(reply, pipeline.IDENTITY_REPLY)

    async def test_a_person_keeps_the_personal_tools_and_reaches_the_model(self):
        async with httpx.AsyncClient() as client:
            state = self.state(client)
            turn = Turn(text="Please delete the test event from my calendar",
                        satellite_id="assist_satellite.office")
            turn._principal = Principal("hugo", "recognized", "speaker_id", kind="adult")
            with patch("biflok.conversation.fast_path.respond", new_callable=AsyncMock) as fast:
                fast.return_value = None
                reply = await direct_reply(turn, state, TurnTrace(), False)
            self.assertIsNone(reply)

    async def test_mixed_control_applies_the_identity_guard_to_the_remaining_question(self):
        state = self.state(None)
        preferences = SimpleNamespace(mixed_home_control=True)
        for person, expected in ((None, pipeline.IDENTITY_REPLY), ("hugo", None)):
            turn = Turn(text="Turn off the office light and tell me what's on my calendar tomorrow.",
                        satellite_id="assist_satellite.office")
            turn._principal = (Principal(person, "recognized", "speaker_id", kind="adult") if person
                               else Principal(None, "household", "satellite"))
            messages = [{"role": "system", "content": ""}, {"role": "user", "content": turn.text}]
            trace = TurnTrace()
            trace.speaker_context = ""
            with patch("biflok.home_control.reply", new_callable=AsyncMock) as control:
                control.return_value = "The office light is off."
                remainder, prefix, withheld = await split_reply(turn, state, trace, True, preferences, messages)
                control.assert_awaited_once()
            self.assertEqual(prefix, "The office light is off.")
            self.assertEqual(withheld, expected)
            self.assertEqual(remainder.text, "tell me what's on my calendar tomorrow.")

    async def test_every_tool_is_reachable_from_the_words_a_person_says(self):
        """Each tool's own words must offer it; a missing word reads as "I cannot do that"."""
        async with httpx.AsyncClient() as client:
            state = self.state(client)
            state.settings = state.settings.model_copy(update={"browser_url": "https://browser.test"})
            weather = weather_tool(client, "Copenhagen", "en", "metric", "fixture")
            misses = []
            for tool_id, utterances in KEYWORD_CORPUS.items():
                for text in utterances:
                    turn = Turn(text=text, user_id="allowed", bridge_id="fixture")
                    turn._principal = Principal("fixture", "verified", "ha_user", kind="adult")
                    runtime = pipeline.runtime_for(state, turn, weather=weather, request_text=text,
                                                   trace=TurnTrace())
                    if tool_id not in runtime.registry.tools:
                        misses.append((tool_id, text))
            self.assertEqual(misses, [])

    async def test_recipe_scaling_preserves_ranges_package_sizes_and_unmeasured_lines(self):
        state = self.state(None)
        turn = Turn(text="Scale this recipe from two servings to five.")
        runtime = pipeline.runtime_for(state, turn, MemoryLedger(), request_text=turn.text)
        context = pipeline.turn_context(state, turn)
        result = await runtime.executor.invoke("recipes.scale", {
            "original_servings": 2,
            "target_servings": 5,
            "ingredients": [
                {"amount": "1 1/2", "text": "cups flour"},
                {"amount": "0,5", "upper_amount": "1", "text": "tsp cumin"},
                {"amount": "2", "text": "× 400 g cans of tomatoes"},
                {"text": "salt to taste"},
            ],
        }, context, runtime.budget)
        self.assertEqual(result.status, "read")
        self.assertEqual(result.data, {"servings": 5, "ingredients": [
            {"text": "3 3/4 cups flour", "scaled": True},
            {"text": "1 1/4–2 1/2 tsp cumin", "scaled": True},
            {"text": "5 × 400 g cans of tomatoes", "scaled": True},
            {"text": "salt to taste", "scaled": False},
        ]})

    async def test_noise_offers_no_tools(self):
        async with httpx.AsyncClient() as client:
            state = self.state(client)
            for text in ("um, hmm", "...?!", "good morning", "how are you", "thanks", "never mind"):
                turn = Turn(text=text, user_id="allowed", bridge_id="fixture")
                turn._principal = Principal("fixture", "verified", "ha_user", kind="adult")
                runtime = pipeline.runtime_for(state, turn, request_text=text, trace=TurnTrace())
                self.assertEqual(set(runtime.registry.tools), set(), text)

    @staticmethod
    def state(client):
        bridge = BridgeCache()
        bridge.snapshots["fixture"] = (object(), {"light.office": EntityState(state="on")})
        return SimpleNamespace(
            settings=Settings(
                api_key="fixture", primary=Backend(url="https://fixture.test", model="fixture"),
                web_search_url="https://fixture.test", tools_enabled=True,
                tool_adults={"allowed"}, tool_light_targets={"light.office"},
            ),
            db=None, bridge=bridge, client=client, router=Router(Catalog()),
            configured_tools=[], approvals=Approvals(b"fixture"), secret_box=None,
        )


class BridgelessLightTests(unittest.IsolatedAsyncioTestCase):
    """Without a state bridge the light tool uses the lights Home Assistant reports."""

    async def test_lights_from_home_assistant_offer_the_light_tool(self):
        async with httpx.AsyncClient() as client:
            state = KeywordTests.state(client)
            turn = Turn(text="Set the office light to 50%", user_id="allowed")
            turn._principal = Principal("fixture", "verified", "ha_user", kind="adult")
            self.assertNotIn("light_control", pipeline.runtime_for(state, turn, request_text=turn.text).registry.tools)
            turn._home_lights = ("light.office", "light.kitchen")
            runtime = pipeline.runtime_for(state, turn, request_text=turn.text)
            self.assertIn("light_control", runtime.registry.tools)
            # The operator's narrowing still applies.
            self.assertIn("light.office", runtime.registry.tools["light_control"].description)
            self.assertNotIn("light.kitchen", runtime.registry.tools["light_control"].description)
            self.assertIn("light.office", pipeline.turn_context(state, turn).allowed_targets)

    async def test_the_light_list_is_read_once_and_kept(self):
        calls = []

        def handler(request):
            calls.append(request.url.path)
            if request.url.path == "/api/template":
                # Home Assistant prints the area map as JSON text; a lamp not offered is dropped.
                return httpx.Response(200, text='{"light.office": "Office", "light.blocked": "Hall"}')
            return httpx.Response(200, json=[
                {"entity_id": "light.office", "state": "off", "attributes": {"friendly_name": "Office light"}},
                {"entity_id": "light.gone", "state": "unavailable", "attributes": {}},
                {"entity_id": "light.blocked", "state": "on", "attributes": {}},
                {"entity_id": "switch.fan", "state": "on", "attributes": {}},
            ])

        value = {"url": "https://ha.test", "token": "sealed",
                 "control": {"enabled": True, "mode": "blocklist", "blocklist": ["light.blocked"]}}
        connection = AsyncMock()
        connection.scalar.return_value = value
        db = MagicMock()
        db.connect.return_value.__aenter__.return_value = connection
        box = MagicMock()
        box.decrypt.return_value = "token"
        state = SimpleNamespace(db=db, secret_box=box)
        transport = httpx.MockTransport(handler)
        real = home_control.client_for
        with patch("biflok.home_control.client_for", lambda settings: real(settings, transport=transport)):
            self.assertEqual(await home_control.light_entities(state), ("light.office",))
            self.assertEqual(await home_control.light_entities(state), ("light.office",))
        self.assertEqual(calls, ["/api/states", "/api/template"])
        self.assertEqual(state.home_light_areas, {"light.office": "Office"})


class AllToolsModeTests(unittest.IsolatedAsyncioTestCase):
    """Every permitted tool on every turn, in one fixed order, for a cacheable prefix."""

    async def test_all_mode_offers_the_same_list_whatever_was_said(self):
        async with httpx.AsyncClient() as client:
            state = KeywordTests.state(client)
            state.settings = state.settings.model_copy(update={"tool_selection": "all"})
            turn = Turn(text="Turn off the office light", user_id="allowed", bridge_id="fixture")
            turn._principal = Principal("fixture", "verified", "ha_user", kind="adult")
            weather = weather_tool(client, "Copenhagen", "en", "metric", "fixture")
            first = pipeline.runtime_for(state, turn, weather=weather, request_text=turn.text)
            second = pipeline.runtime_for(state, turn, weather=weather, request_text="Enlightened about climateology.")
            self.assertEqual(list(first.registry.tools), list(second.registry.tools))
            self.assertEqual(list(first.registry.tools), sorted(first.registry.tools))
            self.assertTrue({"light_control", "weather", "web_search", "ha.state"} <= set(first.registry.tools))
            self.assertEqual(pipeline.schemas(first.registry), pipeline.schemas(second.registry))

    async def test_all_mode_still_withholds_what_the_caller_may_not_use(self):
        async with httpx.AsyncClient() as client:
            state = KeywordTests.state(client)
            state.settings = state.settings.model_copy(update={"tool_selection": "all"})
            turn = Turn(text="hello", bridge_id="fixture")
            turn._principal = Principal(None, "unknown", "none")
            runtime = pipeline.runtime_for(state, turn, request_text=turn.text)
            self.assertNotIn("messaging.broadcast", runtime.registry.tools)
            self.assertFalse(any(tool.startswith(("mail.", "calendar.", "reminders.")) for tool in runtime.registry.tools))


def test_per_turn_context_follows_the_request():
    messages = [{"role": "system", "content": "persona"},
                {"role": "user", "content": "hi\n\n<turn_context>\ntime\n</turn_context>"}]
    pipeline.add_context(messages, "\n\nRouting guidance: home")
    assert messages[0]["content"] == "persona"
    assert messages[1]["content"] == "hi\n\n<turn_context>\ntime\n\nRouting guidance: home\n</turn_context>"
