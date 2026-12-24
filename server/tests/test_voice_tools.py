"""What a voice turn the router only guessed at is allowed to do with tools."""

import json
import re
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from biflok import conversation, pipeline
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.conversation import Turn, TurnTrace
from biflok.conversation_settings import ConversationSettings
from biflok.identity import Principal
from biflok.routing.catalog import Catalog
from biflok.routing.engine import RouteResult, Router
from biflok.routing.live import StaticRouting
from biflok.tools.policy import Approvals

UNSURE = "Tell me something about the ocean"      # no keyword, unaddressed: a guess
UNSURE_ADDRESSED = "Mycroft, tell me something about the ocean"


class ToolRoundTests(unittest.IsolatedAsyncioTestCase):
    """The model's first round, as the router's confidence leaves it."""

    def app(self) -> object:
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
            conversation_routing=True, tools_enabled=True, tool_selection="all",
        )
        app.state.live_routing = StaticRouting(Router(Catalog()))
        app.state.configured_tools = []
        app.state.approvals = Approvals(b"fixture")
        return app

    async def rounds(self, text: str, router: Router | None = None) -> list[dict]:
        """Each request the turn made to the model, in order."""
        app = self.app()
        if router is not None:
            app.state.live_routing = StaticRouting(router)
        seen: list[dict] = []

        def model(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": "Tell me more?"}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        self.addAsyncCleanup(client.aclose)
        app.state.client = client
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation_settings.get", return_value=(ConversationSettings(), None)),
            ):
                response = await api.post("/v1/converse",
                                          json={"text": text, "satellite_id": "assist_satellite.office"},
                                          headers={"Authorization": "Bearer fixture"})
        self.assertEqual(response.status_code, 200, response.text)
        return seen

    async def test_a_guessed_voice_turn_is_offered_no_tool_on_its_first_round(self):
        rounds = await self.rounds(UNSURE)
        self.assertEqual(len(rounds), 1)
        self.assertNotIn("tools", rounds[0])

    async def test_a_voice_turn_that_named_the_assistant_is_offered_its_tools_at_once(self):
        rounds = await self.rounds(UNSURE_ADDRESSED)
        self.assertTrue(rounds[0].get("tools"), "an addressed turn keeps its tools")


    async def test_turn_2170_a_device_command_the_classifier_missed_keeps_its_tools(self):
        async def unavailable(*_):
            return None

        rounds = await self.rounds("Please turn it off then.", Router(Catalog(), classifier=unavailable))
        self.assertTrue(rounds[0].get("tools"), "a device command is not on probation")
        self.assertNotIn("This turn is a guess", rounds[0]["messages"][0]["content"])

    async def test_a_request_the_classifier_missed_is_answered_in_full(self):
        async def unavailable(*_):
            return None

        rounds = await self.rounds(UNSURE, Router(Catalog(), classifier=unavailable))
        self.assertTrue(rounds[0].get("tools"), "a late classifier says nothing about the words")
        self.assertNotIn("This turn is a guess", rounds[0]["messages"][0]["content"])


class UnidentifiedVoiceTests(unittest.IsolatedAsyncioTestCase):
    """What the house lets a voice it does not know do with tools."""

    def app(self) -> object:
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture", max_streams=3),
            conversation_routing=True, tools_enabled=True, tool_selection="all",
        )
        app.state.live_routing = StaticRouting(Router(Catalog()))
        app.state.configured_tools = []
        app.state.approvals = Approvals(b"fixture")
        return app

    async def offered(self, text: str, preferences: ConversationSettings) -> list[str]:
        app = self.app()
        seen: list[dict] = []

        def model(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": "Fine."}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        self.addAsyncCleanup(client.aclose)
        app.state.client = client
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation_settings.get", return_value=(preferences, None)),
            ):
                response = await api.post("/v1/converse",
                                          json={"text": text, "satellite_id": "assist_satellite.office"},
                                          headers={"Authorization": "Bearer fixture"})
        self.assertEqual(response.status_code, 200, response.text)
        return [tool["function"]["name"] for tool in (seen[0].get("tools") or [])]

    async def test_an_unidentified_voice_is_offered_no_subagents(self):
        offered = await self.offered("Mycroft, tell me something about the ocean", ConversationSettings())
        self.assertIn("web.fetch", offered)
        self.assertNotIn("spawn_subagents", offered)

    def test_the_house_shortens_the_tool_rounds_of_a_voice_it_does_not_know(self):
        turn = Turn(text="Turn the kitchen lights on", satellite_id="assist_satellite.kitchen")
        turn._principal = Principal(None, "household", "satellite", shared=True)
        named = turn.model_copy()
        named._principal = Principal("hugo", "recognized", "speaker_id", shared=True)
        preferences = ConversationSettings(voice_unidentified_tool_rounds=1)
        self.assertEqual(conversation.tool_rounds(turn, 8, preferences), 1)
        self.assertEqual(conversation.tool_rounds(named, 8, preferences), 8)


class WebSearchTests(unittest.IsolatedAsyncioTestCase):
    """A search is what a model that did not understand does; the room hears about it."""

    def app(self) -> object:
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
            conversation_routing=True, tools_enabled=True, web_search_url="https://search.test",
            tool_selection="all",
        )
        app.state.live_routing = StaticRouting(Router(Catalog()))
        app.state.configured_tools = []
        app.state.approvals = Approvals(b"fixture")
        return app

    async def turn(self, text: str) -> tuple[list[str], list[bool]]:
        """The tools the first round was offered, and the web switch every runtime was built with."""
        app = self.app()
        seen: list[dict] = []
        web: list[bool] = []
        build = pipeline.runtime_for

        def spy(state, turn, *args, **kwargs):
            web.append(kwargs.get("web", True))
            return build(state, turn, *args, **kwargs)

        def model(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": "Fine."}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        self.addAsyncCleanup(client.aclose)
        app.state.client = client
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation_settings.get", return_value=(ConversationSettings(), None)),
                patch("biflok.pipeline.runtime_for", side_effect=spy),
            ):
                response = await api.post("/v1/converse",
                                          json={"text": text, "satellite_id": "assist_satellite.office"},
                                          headers={"Authorization": "Bearer fixture"})
        self.assertEqual(response.status_code, 200, response.text)
        return [tool["function"]["name"] for tool in (seen[0].get("tools") or [])], web

    async def test_a_guessed_voice_turn_is_built_without_the_web(self):
        _, web = await self.turn(UNSURE)
        self.assertEqual(web, [False], "the runtime the turn was answered with holds no search")

    async def test_a_guessed_voice_turn_that_asks_for_research_may_search(self):
        offered, web = await self.turn("Look up the news about the harbour")
        self.assertEqual(web, [True])
        self.assertIn("web_search", offered)

    async def test_a_voice_turn_that_named_the_assistant_may_search(self):
        offered, web = await self.turn(UNSURE_ADDRESSED)
        self.assertEqual(web, [True])
        self.assertIn("web_search", offered)

    async def test_the_toolset_of_a_guessed_turn_holds_no_search(self):
        """The registry itself, not the round the probation rule empties."""
        app = self.app()
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "Fine."}}]})
        ))
        self.addAsyncCleanup(client.aclose)
        app.state.client = client
        turn = Turn(text=UNSURE, satellite_id="assist_satellite.office")
        turn._principal = Principal(None, "household", "satellite", shared=True)
        trace = TurnTrace(retain_messages=True)
        trace.route = RouteResult(lane="tier1", expert="chat", reason="fallback")
        trace.signals = SimpleNamespace(addressed=False)
        runtime = conversation.tools_for_turn(
            app.state, turn, turn, trace, weather=None,
            messages=[{"role": "system", "content": "Speak briefly."}],
            limit_seconds=30, activity=None, preferences=ConversationSettings(),
        )
        offered = set(runtime.registry.tools)
        self.assertNotIn("web_search", offered)
        self.assertNotIn("news.headlines", offered)
        self.assertNotIn("hf.search_models", offered)
        self.assertIn("web.fetch", offered, "a page the person named is still readable")

    def build(self, route: RouteResult):
        app = self.app()
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "Fine."}}]})
        ))
        self.addAsyncCleanup(client.aclose)
        app.state.client = client
        turn = Turn(text="What's a knockbox?", satellite_id="assist_satellite.office")
        turn._principal = Principal(None, "household", "satellite", shared=True)
        trace = TurnTrace(retain_messages=True)
        trace.route = route
        trace.signals = SimpleNamespace(addressed=False)
        return conversation.tools_for_turn(
            app.state, turn, turn, trace, weather=None,
            messages=[{"role": "system", "content": "Speak briefly."}],
            limit_seconds=30, activity=None, preferences=ConversationSettings(),
        )

    async def test_a_research_turn_must_look_something_up_first(self):
        # Turn 620: "What's a knockbox?" was explained from a guess with web_search on offer.
        runtime = self.build(RouteResult(lane="tier2", expert="research", capabilities=["research"],
                                         reason="structured_router"))
        self.assertTrue(runtime.search_first)
        self.assertEqual(pipeline.first_choice(runtime, 1, [{"name": "web_search"}]), {"tool_choice": "required"})
        self.assertEqual(pipeline.first_choice(runtime, 2, [{"name": "web_search"}]), {})

    async def test_a_weather_turn_and_a_chat_turn_are_not_forced(self):
        weather = self.build(RouteResult(lane="tier2", expert="research", capabilities=["weather"],
                                         reason="structured_router"))
        chat = self.build(RouteResult(lane="tier2", expert="chat", reason="structured_router"))
        self.assertEqual((weather.search_first, chat.search_first), (False, False))

    def test_a_turn_about_the_persons_own_automation_is_not_forced_to_search(self):
        # Turn 783: "Add Model Y to my daily auto-search" was routed to research by the word
        # "search", searched the web and never called the Hive tools.
        research = SimpleNamespace(route=RouteResult(lane="tier1", expert="research",
                                                     capabilities=["research"], reason="keyword"))
        for text in ("Add Model Y to my daily auto-search", "Pause my parcel watch",
                     "Change the morning brief automation to seven"):
            self.assertFalse(conversation.search_first(research, text), text)
        for text in ("Search for the ferry timetable", "What's a knockbox?", "Watch out for what?"):
            self.assertTrue(conversation.search_first(research, text), text)

    def test_the_rule_itself(self):
        household = Turn(text="Tell me something about the ocean", satellite_id="assist_satellite.office")
        household._principal = Principal(None, "household", "satellite", shared=True)
        guess = RouteResult(lane="tier1", expert="chat", reason="fallback")
        trace = SimpleNamespace(route=guess, signals=SimpleNamespace(addressed=False))
        self.assertFalse(conversation.web_allowed(household, trace))
        self.assertTrue(conversation.web_allowed(
            Turn(text="Search for the ferry timetable", satellite_id="assist_satellite.office"), trace))


LONG = ("The ocean covers most of the planet and holds an enormous amount of heat, "
        "which the currents move around the globe over long periods of time, and that is "
        "why the sea keeps the coast mild.")


class ClarifyTests(unittest.IsolatedAsyncioTestCase):
    """A turn nobody is sure was meant for the assistant is answered as a question."""

    def app(self) -> object:
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
            conversation_routing=True, tools_enabled=True, web_search_url="https://search.test",
            tool_selection="all",
        )
        app.state.live_routing = StaticRouting(Router(Catalog()))
        app.state.configured_tools = []
        app.state.approvals = Approvals(b"fixture")
        return app

    async def answered(self, text: str) -> tuple[str, str]:
        """The system prompt the model was given, and the reply the room heard."""
        app = self.app()
        seen: list[dict] = []

        def model(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": LONG}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        self.addAsyncCleanup(client.aclose)
        app.state.client = client
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation_settings.get", return_value=(ConversationSettings(), None)),
            ):
                response = await api.post("/v1/converse",
                                          json={"text": text, "satellite_id": "assist_satellite.office"},
                                          headers={"Authorization": "Bearer fixture"})
        self.assertEqual(response.status_code, 200, response.text)
        return seen[0]["messages"][0]["content"], response.json()["text"]

    async def test_a_guessed_voice_turn_is_told_to_ask_and_answers_briefly(self):
        prompt, reply = await self.answered(UNSURE)
        self.assertIn("ask one short question", prompt)
        self.assertIn("do not search", prompt)
        self.assertLessEqual(len(reply.split()), conversation.CLARIFY_WORDS + conversation.CLARIFY_FINISH, reply)
        self.assertLess(len(reply), len(LONG))

    async def test_a_turn_the_router_read_is_answered_in_full(self):
        prompt, reply = await self.answered("What is the weather in Copenhagen?")
        self.assertNotIn("ask one short question", prompt)
        self.assertEqual(reply, LONG)

    def test_the_cap_stops_at_a_sentence_the_words_already_reach(self):
        self.assertEqual(conversation.short_reply("One. Two."), "One. Two.")
        said = ("It is probably the TV. The room is quiet now and nothing else is playing in "
                "the kitchen tonight, so I would not worry about it at all.")
        self.assertEqual(conversation.short_reply(said), "It is probably the TV.")
        self.assertEqual(len(conversation.short_reply(" ".join(["word"] * 40)).split()), 20)

    def test_a_guessed_answer_finishes_its_sentence(self):
        joke = ("A man walks into a bar and sits down next to a horse wearing a hat. He orders a beer, "
                "then turns to the horse and asks. And so on and so on.")
        whole = joke.removesuffix(" And so on and so on.")
        self.assertEqual(conversation.short_reply(joke, finish=15), whole)
        for split in (r"\s*\S+", r"\S+\s*", r"(?s).+"):
            with self.subTest(split=split):
                shortener = conversation.Shorten(finish=15)
                self.assertEqual("".join(shortener.feed(part) for part in re.findall(split, joke)).strip(), whole)
        endless = " ".join(["word"] * 60)
        shortener = conversation.Shorten(finish=15)
        self.assertEqual(len("".join(shortener.feed(part) for part in re.findall(r"\s*\S+", endless)).split()), 35)

    def test_a_cut_at_a_clause_ends_as_a_sentence(self):
        # Turn 602 was spoken as "…an alloy of copper,."
        said = ("Danish twenty krone coins are made of an alloy of copper, aluminium and nickel, "
                "which gives them their golden colour and keeps them from tarnishing quickly.")
        self.assertEqual(conversation.short_reply(said),
                         "Danish twenty krone coins are made of an alloy of copper, aluminium and nickel.")
        for split in (r"\s*\S+", r"\S+\s*"):
            with self.subTest(split=split):
                shortener = conversation.Shorten(limit=10)
                spoken = "".join(shortener.feed(part) for part in re.findall(split, said))
                self.assertEqual(spoken.strip(), "Danish twenty krone coins are made of an alloy of.")
                shortener = conversation.Shorten(limit=11)
                spoken = "".join(shortener.feed(part) for part in re.findall(split, said))
                self.assertEqual(spoken.strip(), "Danish twenty krone coins are made of an alloy of copper.")

    def test_a_failed_classifier_is_no_guess_for_a_recognised_speaker(self):
        from types import SimpleNamespace
        route = SimpleNamespace(reason="fallback", classifier="unavailable")
        for status, unsure in (("recognized", False), ("probable", True), ("unknown", True), (None, True)):
            with self.subTest(status=status):
                trace = SimpleNamespace(route=route, signals=SimpleNamespace(speaker_status=status))
                self.assertEqual(conversation.unsure_route(trace), unsure)
        # A classifier that did read the words and was unsure still makes a guess.
        trace = SimpleNamespace(route=SimpleNamespace(reason="semantic", classifier="low_confidence"),
                                signals=SimpleNamespace(speaker_status="recognized"))
        self.assertTrue(conversation.unsure_route(trace))
