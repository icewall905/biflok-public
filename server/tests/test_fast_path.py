"""Verify deterministic dispatch through the normal conversation routes."""

import asyncio
from contextlib import asynccontextmanager
import json
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from biflok import fast_path, pipeline
from biflok.api import create_app
from biflok.bridge import BridgeCache, EntityState
from biflok.config import Backend, Settings
from biflok.identity import Principal
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.settings_store import HomeAssistantSettings
from biflok.tools.execution import Budget, Decision
from biflok.tools.ledger import MemoryLedger
from biflok.tools.lists import ShoppingChange
from biflok.tools.policy import Approvals


class FastPathTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        state = self.app.state
        state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        state.router = Router(Catalog())
        state.bridge = BridgeCache()
        state.bridge.snapshots["fixture"] = (object(), {"light.example": EntityState(state="on")})
        state.db = None
        state.approvals = Approvals(b"fixture")
        state.configured_tools = []
        self.calls = 0
        self.trace_spans = []
        backend = httpx.AsyncClient(transport=httpx.MockTransport(self.model))
        state.client = backend
        self.addAsyncCleanup(backend.aclose)
        patcher = patch("biflok.conversation.db.active_config", return_value={"id": 0, "system_prompt": "Fixture"})
        patcher.start()
        self.addCleanup(patcher.stop)

        async def store_trace(engine, turn, spans):
            self.trace_spans = spans
            return 1

        save = patch("biflok.conversation.db.save_trace", side_effect=store_trace)
        save.start()
        self.addCleanup(save.stop)
        self.api = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://biflok.test",
            headers={"Authorization": "Bearer fixture"},
        )
        self.addAsyncCleanup(self.api.aclose)

    def model(self, request):
        self.calls += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": "Model fixture reply"}}]})

    async def send(self, body, **kwargs):
        async with asyncio.timeout(5):
            return await self.api.post("/v1/converse", json=body, **kwargs)

    async def test_shadow_recognizes_device_intent_and_reports_unavailable_controls(self):
        self.app.state.settings.fast_path_mode = "shadow"
        self.app.state.router.catalog.entities["office lamp"] = "light.example"
        response = await self.send({"text": "Turn off the office lamp"})
        self.assertIn("Device controls are unavailable", response.json()["text"])
        self.assertEqual(self.calls, 0)
        self.assertIn(("route.fast.light.turn_off", "observed"),
                      [(span["stage"], span["outcome"]) for span in self.trace_spans])

    async def test_active_snapshot_read_streams_without_the_model(self):
        self.app.state.settings.fast_path_mode = "active"
        response = await self.send(
            {"text": "What is the state of light.example?", "bridge_id": "fixture"},
            headers={"Accept": "text/event-stream"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("light.example is on.", response.text)
        self.assertIn("event: done", response.text)
        self.assertEqual(self.calls, 0)
        self.assertIn("route.fast.ha.state", [span["stage"] for span in self.trace_spans])

    async def test_active_read_cannot_access_another_snapshot(self):
        self.app.state.settings.fast_path_mode = "active"
        response = await self.send({"text": "Get state of light.example", "bridge_id": "other"})
        self.assertIn("can't see a current state", response.json()["text"])
        self.assertEqual(self.calls, 0)

    async def test_active_timer_respects_the_tool_gate(self):
        self.app.state.settings.fast_path_mode = "active"
        response = await self.send({"text": "Set a timer for five minutes"})
        self.assertIn("Scheduling is switched off", response.json()["text"])
        self.assertEqual(self.calls, 0)

    async def test_active_relative_timer_dispatches_only_the_duration_and_label(self):
        self.app.state.settings.fast_path_mode = "active"
        self.app.state.settings.tools_enabled = True
        actor = Principal("owner", "verified", "ha_user", kind="adult")
        invoke = AsyncMock(return_value=Decision(status="applied", tool="timers.start", data={"timer_id": 1}))
        runtime = SimpleNamespace(executor=SimpleNamespace(invoke=invoke), budget=Budget())
        with (patch("biflok.fast_path.pipeline.runtime_for", return_value=runtime),
              patch("biflok.identity.resolve", return_value=actor)):
            response = await self.send({"text": "Set a pasta timer for five minutes", "user_id": "owner"})
        self.assertEqual(response.json()["text"], "Pasta timer set for 5 minutes.")
        name, arguments, context, _ = invoke.await_args.args
        self.assertEqual((name, arguments), ("timers.start", {"label": "pasta", "duration_seconds": 300}))
        self.assertEqual(context.actor.id, "owner")
        self.assertEqual(self.calls, 0)

    async def shopping(self, text, *, last="yogurt", age=10, status="applied"):
        state = self.app.state
        state.settings.fast_path_mode = "active"
        state.settings.tools_enabled = True
        state.shopping_change = ShoppingChange(last, monotonic() - age) if last else None
        invoke = AsyncMock(return_value=Decision(status=status, tool="lists.add", data={}))
        runtime = SimpleNamespace(executor=SimpleNamespace(invoke=invoke), budget=Budget(),
                                  registry=SimpleNamespace(tools={"lists.add": 1, "lists.remove": 1}))
        with patch("biflok.fast_path.pipeline.runtime_for", return_value=runtime):
            with patch("biflok.fast_path.pipeline.turn_context", return_value=None):
                reply = await fast_path.shopping_followup_reply(
                    state, SimpleNamespace(text=text), "active", lambda *_: None, 0.0)
        return reply, [call.args[:2] for call in invoke.await_args_list]

    async def test_turn_2318_also_add_goes_on_the_shopping_list_without_the_model(self):
        reply, calls = await self.shopping("Also add pecan nuts, please.", last="soft caramels")
        self.assertEqual(reply, "Added pecan nuts.")
        self.assertEqual(calls, [("lists.add", {"list": "shopping", "item": "pecan nuts"})])
        reply, calls = await self.shopping("And add milk and rye bread too")
        self.assertEqual(reply, "Added milk and rye bread.")
        self.assertEqual([values["item"] for _, values in calls], ["milk", "rye bread"])

    async def test_turn_2271_take_it_back_off_removes_the_item_just_added(self):
        for text in ("Take it back off again.", "Take it back off the list.", "Remove that from the shopping list"):
            with self.subTest(text=text):
                reply, calls = await self.shopping(text)
                self.assertEqual(reply, "Yogurt is off the shopping list.")
                self.assertEqual(calls, [("lists.remove", {"list": "shopping", "item": "yogurt"})])

    async def test_a_failed_list_write_is_never_said_to_be_done(self):
        reply, _ = await self.shopping("Also add pecan nuts, please.", status="unverified")
        self.assertEqual(reply, "I couldn't add pecan nuts to the shopping list.")

    async def test_list_followups_need_a_recent_addition_and_an_item(self):
        for text, options in (
            ("Also add pecan nuts, please.", {"last": None}), ("Take it back off again.", {"age": 121}),
            ("Add ten minutes to the timer", {}), ("Also add a reminder", {}), ("Remove that", {}),
            ("Take it off the stove", {}), ("Add it", {}), ("Add 5 plus 6", {}), ("Turn it off", {}),
        ):
            with self.subTest(text=text):
                self.assertEqual(await self.shopping(text, **options), (None, []))

    async def test_voice_timer_clarification_reopens_and_starts_one_timer(self):
        self.app.state.settings.fast_path_mode = "active"
        self.app.state.settings.tools_enabled = True
        actor = Principal("owner", "verified", "ha_user", kind="adult")
        invoke = AsyncMock(return_value=Decision(status="applied", tool="timers.start", data={"timer_id": 1}))
        runtime = SimpleNamespace(executor=SimpleNamespace(invoke=invoke), budget=Budget())
        origin = {"satellite_id": "assist_satellite.office", "user_id": "owner"}
        stream = {"Accept": "text/event-stream"}
        prompt = fast_path.TIMER_DURATION_PROMPT
        with (patch("biflok.fast_path.pipeline.runtime_for", return_value=runtime),
              patch("biflok.identity.resolve", return_value=actor)):
            first = await self.send({**origin, "text": "Set a timer"}, headers=stream)
            self.assertIn(prompt, first.text)
            self.assertIn('"continue_conversation": true', first.text)
            invoke.assert_not_awaited()
            second = await self.send({
                **origin, "text": "Ten minutes", "previous_assistant_reply": prompt,
                "history": [{"role": "user", "content": "Set a timer"},
                            {"role": "assistant", "content": prompt}],
            }, headers=stream)
        self.assertIn("timer set for 10 minutes", second.text.casefold())
        invoke.assert_awaited_once()
        name, arguments, context, _ = invoke.await_args.args
        self.assertEqual((name, arguments), ("timers.start", {"label": "Timer", "duration_seconds": 600}))
        self.assertEqual(context.actor.id, "owner")
        self.assertEqual(self.calls, 0)

    async def test_unknown_voice_can_start_a_room_timer_without_speaker_history(self):
        state = self.app.state
        state.settings.fast_path_mode = "active"
        state.settings.tools_enabled = True
        household = Principal(None, "household", "satellite", shared=True)
        create = AsyncMock(return_value=(SimpleNamespace(message="Timer"), True))
        origin = {"satellite_id": "assist_satellite.kitchen", "conversation_id": "room-timer-fixture"}
        headers = {"Accept": "text/event-stream"}
        start = fast_path.start_room_timer

        async def start_with_fixture_db(_state, *args):
            return await start(SimpleNamespace(db=object()), *args)

        with (patch("biflok.identity.resolve", return_value=household),
              patch("biflok.fast_path.JobQueue", return_value=SimpleNamespace(create=create)),
              patch("biflok.fast_path.start_room_timer", side_effect=start_with_fixture_db)):
            first = await self.send({**origin, "text": "Set a timer"}, headers=headers)
            self.assertIn(fast_path.TIMER_DURATION_PROMPT, first.text)
            self.assertIn('"continue_conversation": true', first.text)
            create.assert_not_awaited()
            noisy = await self.send({**origin, "text": "Ten minutes. It's like a wide genome."}, headers=headers)
            self.assertIn("I heard some extra words", noisy.text)
            self.assertIn('"continue_conversation": true', noisy.text)
            create.assert_not_awaited()
            second = await self.send({**origin, "text": "Ten minutes"}, headers=headers)
        self.assertIn("timer set for 10 minutes", second.text.casefold())
        create.assert_awaited_once()
        owner, job = create.await_args.args
        self.assertEqual(owner, "household:assist_satellite.kitchen")
        self.assertEqual((job.kind, job.origin_satellite), ("timer", "assist_satellite.kitchen"))
        self.assertEqual(self.calls, 0)

    async def test_turns_984_985_a_room_timer_said_another_way_still_starts(self):
        state = self.app.state
        state.settings.fast_path_mode = "active"
        state.settings.tools_enabled = True
        start = fast_path.start_room_timer
        for principal, text in (
            (Principal(None, "household", "satellite", shared=True), "I said a meatball timer for 10 minutes."),
            (Principal("hugo", "probable", "said_name", kind="adult"),
             "It's Hugo. Please set the 10-minute meatball timer."),
        ):
            create = AsyncMock(return_value=(SimpleNamespace(message="meatball"), True))

            async def start_with_fixture_db(_state, *args):
                return await start(SimpleNamespace(db=object()), *args)

            with (patch("biflok.identity.resolve", return_value=principal),
                  patch("biflok.fast_path.JobQueue", return_value=SimpleNamespace(create=create)),
                  patch("biflok.fast_path.start_room_timer", side_effect=start_with_fixture_db)):
                response = await self.send({"satellite_id": "assist_satellite.kitchen", "text": text})
            self.assertEqual(response.json()["text"], "Meatball timer set for 10 minutes.", text)
            owner, job = create.await_args.args
            self.assertEqual(owner, "household:assist_satellite.kitchen")
            self.assertEqual(job.message, "meatball")
        self.assertEqual(self.calls, 0)

    async def test_turns_778_980_an_unnamed_voice_hears_how_long_the_room_timer_has_left(self):
        state = self.app.state
        state.settings.fast_path_mode = "active"
        state.settings.tools_enabled = True
        invoke = AsyncMock(return_value=Decision(status="read", tool="timers.list", data={
            "timers": [], "next_after": None}))
        runtime = SimpleNamespace(executor=SimpleNamespace(invoke=invoke), budget=Budget())
        for principal, text in ((Principal(None, "household", "satellite", shared=True), "How much time left?"),
                                (Principal("hugo", "probable", "sticky_satellite", sticky=True),
                                 "How much time left on the timer?")):
            with (patch("biflok.fast_path.pipeline.runtime_for", return_value=runtime),
                  patch("biflok.identity.resolve", return_value=principal)):
                response = await self.send({"satellite_id": "assist_satellite.kitchen", "text": text})
            self.assertNotIn("unavailable", response.json()["text"])
            self.assertEqual(invoke.await_args.args[0], "timers.list")
        self.assertEqual(self.calls, 0)

    def test_room_timer_phrasings(self):
        self.assertIsNone(fast_path.room_timer_phrase("set the oven to 200 degrees"))
        self.assertIsNone(fast_path.room_timer_phrase("i said turn off the light"))
        self.assertEqual(fast_path.room_timer_phrase("okay, set a 5 minute tea timer"),
                         "set a 5 minute tea timer")

    def test_turn_1742_a_lead_in_sentence_does_not_hide_the_timer(self):
        self.assertEqual(fast_path.room_timer_phrase("i'm a guest. please set a timer for 10 minutes."),
                         "set a timer for 10 minutes.")
        self.assertEqual(fast_path.room_timer_phrase("hi there! set a timer for 5 minutes"),
                         "set a timer for 5 minutes")
        # A lead-in that asks something of its own stays with the model.
        self.assertIsNone(fast_path.room_timer_phrase("cancel the pasta timer. set a timer for 5 minutes"))
        self.assertIsNone(fast_path.room_timer_phrase("stop the music. set a timer for 5 minutes"))
        self.assertIsNone(fast_path.room_timer_phrase("i'm a guest. what's the weather?"))

    async def test_turns_1741_1742_anyone_at_a_speaker_sets_the_rooms_timer(self):
        state = self.app.state
        state.settings.fast_path_mode = "active"
        state.settings.tools_enabled = True
        start = fast_path.start_room_timer
        satellite = "assist_satellite.kitchen_speaker_assist_satellite"
        for principal in (
            # Turn 1742: nobody the house knows, at the kitchen speaker.
            Principal(None, "household", "satellite", ("no mapped identity",), shared=True),
            # Turn 1741: Lily, a child the house only half recognised.
            Principal("lily", "probable", "speaker_id", kind="child", shared=True),
            # A guest the house does recognise.
            Principal("visitor", "recognized", "speaker_id", kind="guest", shared=True),
        ):
            create = AsyncMock(return_value=(SimpleNamespace(message="Timer"), True))

            async def start_with_fixture_db(_state, *args):
                return await start(SimpleNamespace(db=object()), *args)

            with (patch("biflok.identity.resolve", return_value=principal),
                  patch("biflok.fast_path.JobQueue", return_value=SimpleNamespace(create=create)),
                  patch("biflok.fast_path.start_room_timer", side_effect=start_with_fixture_db)):
                response = await self.send({"satellite_id": satellite, "area_id": "kitchen",
                                            "text": "I'm a guest. Please set a timer for 10 minutes."})
            text = response.json()["text"]
            self.assertNotIn("who's speaking", text)
            self.assertNotIn("profile", text)
            self.assertIn("10 minutes", text, principal)
            owner, job = create.await_args.args
            self.assertEqual(owner, f"household:{satellite}")
            self.assertEqual((job.kind, job.origin_satellite), ("timer", satellite))
        self.assertEqual(self.calls, 0)

    async def test_got_it_at_the_speaker_answers_the_rooms_timer(self):
        state = self.app.state
        state.settings.fast_path_mode = "active"
        acknowledge = AsyncMock(return_value=41)
        satellite = "assist_satellite.kitchen"
        records = []
        for principal, text in (
            (Principal(None, "household", "satellite", shared=True), "Got it"),
            (Principal("lily", "probable", "speaker_id", kind="child", shared=True), "Stop the timer."),
            (Principal(None, "household", "satellite", shared=True), "Okay, thanks!"),
        ):
            turn = SimpleNamespace(text=text, satellite_id=satellite, _principal=principal,
                                   area_id="kitchen")
            with patch("biflok.fast_path.JobQueue",
                       return_value=SimpleNamespace(acknowledge_room_timer=acknowledge)):
                reply = await fast_path.acknowledge_room_timer(
                    SimpleNamespace(db=object(), settings=state.settings), turn, "active",
                    lambda *args: records.append(args), 0.0)
            self.assertEqual(reply, fast_path.ROOM_TIMER_ACK_REPLY, text)
            # Only words that say "timer" may answer a timer that is no longer asking.
            acknowledge.assert_awaited_with(satellite, named="timer" in text.casefold())
        # Nothing to answer: the turn goes on as it would have.
        quiet = AsyncMock(return_value=None)
        turn = SimpleNamespace(text="stop", satellite_id=satellite,
                               _principal=Principal(None, "household", "satellite", shared=True))
        with patch("biflok.fast_path.JobQueue", return_value=SimpleNamespace(acknowledge_room_timer=quiet)):
            self.assertIsNone(await fast_path.acknowledge_room_timer(
                SimpleNamespace(db=object(), settings=state.settings), turn, "active",
                lambda *args: None, 0.0))
        # Something else entirely, or no speaker, is never read as an answer.
        unused = AsyncMock()
        for turn in (SimpleNamespace(text="stop the music and play jazz", satellite_id=satellite,
                                     _principal=Principal(None, "household", "satellite", shared=True)),
                     SimpleNamespace(text="got it", satellite_id=None,
                                     _principal=Principal("hugo", "verified", "ha_user", kind="adult"))):
            with patch("biflok.fast_path.JobQueue", return_value=SimpleNamespace(acknowledge_room_timer=unused)):
                self.assertIsNone(await fast_path.acknowledge_room_timer(
                    SimpleNamespace(db=object(), settings=state.settings), turn, "active",
                    lambda *args: None, 0.0))
        unused.assert_not_awaited()

    async def test_a_bare_stop_only_answers_a_timer_still_asking(self):
        # "stop" for the music, or "thanks" for a reminder, is not read as the timer's answer
        # once the timer stopped asking: the query is told the words named no timer.
        state = self.app.state
        state.settings.fast_path_mode = "active"
        satellite = "assist_satellite.kitchen"
        for text, named in (("stop", False), ("thanks", False), ("ok", False), ("stop the timer", True),
                            ("alarm off", True)):
            acknowledge = AsyncMock(return_value=None)
            turn = SimpleNamespace(text=text, satellite_id=satellite,
                                   _principal=Principal(None, "household", "satellite", shared=True))
            with patch("biflok.fast_path.JobQueue", return_value=SimpleNamespace(acknowledge_room_timer=acknowledge)):
                self.assertIsNone(await fast_path.acknowledge_room_timer(
                    SimpleNamespace(db=object(), settings=state.settings), turn, "active", lambda *args: None, 0.0))
            acknowledge.assert_awaited_once_with(satellite, named=named)

    async def test_the_room_timer_query_needs_a_waiting_timer_and_an_open_prompt_for_bare_words(self):
        from biflok.jobs import JobQueue

        seen = []

        class Connection:
            async def scalar(self, statement, parameters):
                seen.append((str(statement), parameters))
                return None

        @asynccontextmanager
        async def begin():
            yield Connection()

        await JobQueue(SimpleNamespace(begin=begin)).acknowledge_room_timer("assist_satellite.kitchen")
        sql, parameters = seen[0]
        self.assertIn("COALESCE(notify_status, 'pending') IN ('pending', 'failed')", sql)
        self.assertIn("speaker_prompt_until > now() OR CAST(:named AS boolean)", sql)
        self.assertFalse(parameters["named"])

    async def test_active_device_write_without_adapter_falls_through_to_the_turn(self):
        self.app.state.settings.fast_path_mode = "active"
        self.app.state.router.catalog.entities["office lamp"] = "light.example"
        response = await self.send({"text": "Turn off the office lamp"})
        # The fast path no longer answers for itself. With tools off, the normal
        # device guard replies without the model claiming a change.
        self.assertNotEqual(response.json()["text"], "That action is unavailable in Biflok.")
        self.assertEqual(self.calls, 0)
        self.assertIn("route.fast.light.turn_off", [span["stage"] for span in self.trace_spans])

    async def test_unmatched_prompt_uses_the_model_in_active_mode(self):
        self.app.state.settings.fast_path_mode = "active"
        response = await self.send({"text": "Why is the sky blue?"})
        self.assertEqual(response.json()["text"], "Model fixture reply")
        self.assertEqual(self.calls, 1)

    async def test_qualified_timer_does_not_dispatch_its_duration(self):
        state = self.app.state
        state.settings.fast_path_mode = "active"
        with patch("biflok.fast_path.pipeline.runtime_for") as runtime:
            response = await self.send({"text": "Set a timer for five minutes if the pasta is boiling"})
        runtime.assert_not_called()
        self.assertEqual(response.json()["text"], "Model fixture reply")
        self.assertEqual(self.calls, 1)

    async def test_a_satellite_hears_a_spoken_hundreds_sum_answered(self):
        self.app.state.settings.fast_path_mode = "active"
        response = await self.send({
            "text": "What is two hundred and eighty-eight plus one hundred forty-four?",
            "satellite_id": "assist_satellite.fixture_scale",
        })
        self.assertEqual(response.json()["text"], "432.")
        self.assertEqual(self.calls, 0)

    async def test_a_satellite_can_add_to_the_answer_it_just_heard(self):
        self.app.state.settings.fast_path_mode = "active"
        room = {"satellite_id": "assist_satellite.fixture_arithmetic"}
        self.assertEqual((await self.send({"text": "What is 287 plus 1?", **room})).json()["text"], "288.")
        self.assertEqual((await self.send({"text": "Add one to that number", **room})).json()["text"], "289.")
        self.assertEqual(self.calls, 0)

    async def test_a_sum_is_answered_with_the_fast_path_off_or_in_shadow(self):
        for mode in ("off", "shadow"):
            self.app.state.settings.fast_path_mode = mode
            response = await self.send({"text": "What is six plus four?"})
            self.assertEqual(response.json()["text"], "10.", mode)
        self.assertEqual(self.calls, 0)

    async def test_a_device_read_stays_behind_the_fast_path_mode(self):
        self.app.state.settings.fast_path_mode = "off"
        response = await self.send({"text": "What is the state of light.example?", "bridge_id": "fixture"})
        self.assertEqual(response.json()["text"], "Model fixture reply")
        self.assertEqual(self.calls, 1)

    async def test_a_clock_question_is_answered_without_the_model(self):
        self.app.state.settings.fast_path_mode = "active"
        response = await self.send({"text": "What time is it?",
                                    "satellite_id": "assist_satellite.fixture_clock"})
        self.assertRegex(response.json()["text"],
                         r"^It's [a-z-]+ (?:o'clock|oh [a-z]+|[a-z-]+) "
                         r"(?:in the (?:morning|afternoon|evening)|at night)\.$")
        self.assertEqual(self.calls, 0)
        self.assertIn(("route.fast.time", "ok"),
                      [(span["stage"], span["outcome"]) for span in self.trace_spans])

    async def test_a_clock_question_is_answered_with_the_fast_path_off_or_in_shadow(self):
        for mode in ("off", "shadow"):
            self.app.state.settings.fast_path_mode = mode
            response = await self.send({"text": "What's the time?", "satellite_id": "assist_satellite.fixture_clock2"})
            self.assertTrue(response.json()["text"].startswith("It's "), mode)
        self.assertEqual(self.calls, 0)

    async def test_back_to_back_light_commands_are_not_said_the_same_way(self):
        # Repeated commands to one lamp are answered five different ways, then start again.
        state = self.app.state
        state.settings.fast_path_mode = "active"
        state.router.catalog.entities["office lamp"] = "light.example"
        invoke = AsyncMock(return_value=Decision(status="applied", tool="light_control", data={
            "name": "Office Lamp", "state": "on", "percent": 40}))
        runtime = SimpleNamespace(executor=SimpleNamespace(invoke=invoke), budget=Budget())
        said = []
        with patch("biflok.fast_path.pipeline.light_runtime", return_value=runtime):
            for _ in range(6):
                said.append((await self.send({"text": "Dim the office lamp to 40 percent"})).json()["text"])
        self.assertEqual(len(set(said[:5])), 5, said)
        self.assertEqual(said[5], said[0])
        for reply in said:
            self.assertIn("Office Lamp", reply)
            self.assertIn("40 percent", reply)
        self.assertEqual(self.calls, 0)

    async def test_full_shadow_keeps_json_reply_when_voice_route_is_silent(self):
        state = self.app.state
        state.settings.routing_shadow = True
        response = await self.send({"text": "um", "satellite_id": "assist_satellite.fixture"})
        self.assertEqual(response.json()["text"], "Model fixture reply")
        self.assertFalse(response.json()["silent"])
        self.assertIn(("route.shadow", "silent"),
                      [(span["stage"], span["outcome"]) for span in self.trace_spans])

    async def test_full_shadow_records_direct_stream_proposal_without_dispatch(self):
        state = self.app.state
        state.settings.routing_shadow = True
        state.router.catalog.entities["office lamp"] = "light.example"
        with patch("biflok.fast_path.pipeline.runtime_for") as runtime:
            response = await self.send({"text": "Turn off the office lamp"},
                                       headers={"Accept": "text/event-stream"})
        self.assertIn("Device controls are unavailable", response.text)
        self.assertIn("event: done", response.text)
        runtime.assert_not_called()
        self.assertIn(("route.shadow.operation", "light.turn_off"),
                      [(span["stage"], span["outcome"]) for span in self.trace_spans])
        self.assertNotIn("light.example", str(self.trace_spans))

    async def test_full_shadow_failure_does_not_change_reply(self):
        state = self.app.state
        state.settings.routing_shadow = True
        with patch.object(state.router, "route", side_effect=RuntimeError("fixture input")):
            response = await self.send({"text": "Why is the sky blue?"})
        self.assertEqual(response.json()["text"], "Model fixture reply")
        self.assertIn(("route.shadow", "error"),
                      [(span["stage"], span["outcome"]) for span in self.trace_spans])
        self.assertNotIn("fixture input", str(self.trace_spans))

    async def test_full_shadow_times_out_and_cancels_the_router(self):
        state = self.app.state
        state.settings.routing_shadow = True
        stopped = asyncio.Event()

        async def route(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with (
            patch.object(state.router, "route", side_effect=route),
            patch("biflok.routing.shadow.SHADOW_TIMEOUT_SECONDS", 0.01),
        ):
            response = await self.send({"text": "Why is the sky blue?"})
        self.assertEqual(response.json()["text"], "Model fixture reply")
        self.assertTrue(stopped.is_set())
        self.assertIn(("route.shadow", "timeout"),
                      [(span["stage"], span["outcome"]) for span in self.trace_spans])


class LightLevelTests(unittest.IsolatedAsyncioTestCase):
    """A level reaches Home Assistant from the fast path, with no model involved."""

    def light_fixture(self):
        light = {"state": "on", "attributes": {
            "friendly_name": "Office Lamp", "brightness": 255, "color_temp_kelvin": 2700,
            "supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2202,
            "max_color_temp_kelvin": 6535,
        }}
        posts = []

        def respond(request):
            if request.method == "POST":
                data = json.loads(request.content)
                posts.append(data)
                if "brightness_pct" in data:
                    light["attributes"]["brightness"] = round(data["brightness_pct"] * 255 / 100)
                if "color_temp_kelvin" in data:
                    light["attributes"]["color_temp_kelvin"] = data["color_temp_kelvin"]
            return httpx.Response(200, json=light)

        return light, posts, respond

    async def respond_with(self, text, respond, *, area="office", bridgeless=False, assist=False,
                           household=False, satellite=None, decay=False):
        catalog = Catalog()
        if not bridgeless and not assist:
            catalog.areas = {"office": "light.example"}
        @asynccontextmanager
        async def transaction():
            yield SimpleNamespace(scalar=AsyncMock(return_value={"control": {"enabled": True, "mode": "all"}}))

        bridge = BridgeCache()
        bridge.snapshots["fixture"] = (object(), {} if assist else {"light.example": EntityState(state="on")})
        state = SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="https://fixture.test", model="fixture"),
                              fast_path_mode="active", tools_enabled=True,
                              tool_selection="decay" if decay else "keywords"),
            router=Router(catalog), bridge=bridge, db=SimpleNamespace(begin=transaction),
            approvals=Approvals(b"fixture"), secret_box=None, configured_tools=[],
            home_light_aliases={"office lamp": "light.example", "office": "light.example"},
        )
        turn = SimpleNamespace(turn_id=uuid4(), text=text, area_id=area, conversation_id="chat",
                               bridge_id=None if bridgeless else "fixture",
                               persona="mycroft", satellite_id=satellite, device_id=None, agent_id=None,
                               _home_lights=("light.example",) if bridgeless or assist else ())
        turn._principal = Principal(None, "household", "satellite", shared=True) if household \
            else Principal("fixture", "verified", "ha_user", kind="adult")
        spans = []
        with (
            patch("biflok.pipeline.PostgresLedger", return_value=MemoryLedger()),
            patch("biflok.home_control.home_assistant_from_value",
                  return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
            patch("biflok.home_control.client_for", side_effect=lambda settings: httpx.AsyncClient(
                base_url=settings.url, transport=httpx.MockTransport(respond))),
        ):
            answer = await fast_path.respond(
                state, turn, lambda stage, started, outcome: spans.append((stage, outcome)))
        return answer, spans

    async def test_a_mood_is_applied_without_the_model(self):
        light, posts, respond = self.light_fixture()
        answer, spans = await self.respond_with("Make the office cosier", respond)
        self.assertEqual((answer, posts), ("Office Lamp is on at 20 percent, candlelight.",
                                           [{"entity_id": "light.example", "transition": .4,
                                             "brightness_pct": 20.0, "color_temp_kelvin": 2202}]))
        self.assertIn(("route.fast.light.set", "applied"), spans)

    async def test_a_percentage_changes_only_the_brightness(self):
        light, posts, respond = self.light_fixture()
        answer, _ = await self.respond_with("Dim the office light to 40 percent", respond)
        self.assertEqual(answer, "Office Lamp is on at 40 percent, warm white.")
        self.assertEqual(posts[-1]["brightness_pct"], 40)
        # The room kept the colour it had: a request about brightness moves one axis.
        self.assertNotIn("color_temp_kelvin", posts[-1])

    async def test_decay_records_an_applied_fast_path_write_without_target_context(self):
        light, posts, respond = self.light_fixture()
        with patch("biflok.fast_path.pipeline.record_light_results",
                   wraps=pipeline.record_light_results) as record:
            answer, _ = await self.respond_with("Dim the office light to 40 percent", respond, decay=True)
        self.assertIn("40 percent", answer)
        state, turn, decisions = record.call_args.args
        self.assertEqual([decision.status for decision in decisions], ["applied"])
        item = pipeline.tool_decay_store(state).items[pipeline.tool_decay_key(turn)]
        self.assertIn("light_control", item.tools)
        self.assertIsNone(item.light_entity)

    async def test_decay_does_not_record_a_refused_fast_path_write(self):
        light, posts, respond = self.light_fixture()
        with patch("biflok.fast_path.pipeline.record_light_results",
                   wraps=pipeline.record_light_results) as record:
            answer, _ = await self.respond_with("Make the office lamp red", respond, decay=True)
        self.assertIn("can't do red", answer)
        self.assertEqual(posts, [])
        state, turn, decisions = record.call_args.args
        self.assertEqual([decision.status for decision in decisions], ["unverified"])
        self.assertNotIn(pipeline.tool_decay_key(turn), pipeline.tool_decay_store(state).items)

    async def test_a_warmer_step_inside_one_band_says_it_moved(self):
        light, posts, respond = self.light_fixture()
        light["attributes"]["color_temp_kelvin"] = 3400
        answer, _ = await self.respond_with("Make the office lamp warmer", respond)
        self.assertEqual(answer, "Office Lamp is on at 100 percent, a bit warmer now.")
        self.assertEqual(posts[-1]["color_temp_kelvin"], 2900)

    async def test_without_a_bridge_home_assistant_names_reach_the_lamp(self):
        light, posts, respond = self.light_fixture()
        answer, spans = await self.respond_with("Set the office lamp to 40%", respond, bridgeless=True)
        self.assertEqual(answer, "Office Lamp is on at 40 percent, warm white.")
        self.assertIn(("route.fast.light.brightness", "applied"), spans)

    async def test_a_colour_the_lamp_cannot_show_offers_the_nearest_it_can(self):
        light, posts, respond = self.light_fixture()
        answer, _ = await self.respond_with("Make the office lamp red", respond, bridgeless=True)
        self.assertEqual(posts, [])
        self.assertEqual(answer, "Office Lamp can't do red — want it warm and dim instead?")

    async def test_a_lamp_only_assist_knows_is_applied_on_voice(self):
        # Turn 374: the bridge shared no lamps, so only the Assist light list and the
        # friendly name Home Assistant reported could reach the bathroom light.
        light, posts, respond = self.light_fixture()
        answer, spans = await self.respond_with("Set the office lamp to minimum brightness", respond,
                                                assist=True)
        self.assertEqual(answer, "Office Lamp is on at 1 percent, warm white.")
        self.assertEqual(posts[-1]["brightness_pct"], 1)
        self.assertIn(("route.fast.light.set", "applied"), spans)

    async def test_an_unidentified_voice_at_a_satellite_changes_the_light(self):
        # Turn 439 used to be refused for want of a name; the house switch on the wall is
        # the model now, so an unknown voice at a satellite sets the light.
        light, posts, respond = self.light_fixture()
        answer, spans = await self.respond_with("Set the office light to maximum brightness", respond,
                                                household=True, satellite="assist_satellite.office")
        self.assertEqual(answer, "Office Lamp is on at one hundred percent, warm white.")
        self.assertEqual(posts[-1]["brightness_pct"], 100)
        self.assertIn(("route.fast.light.set", "applied"), spans)

    def test_a_refusal_says_who_is_missing(self):
        # The refusal reason comes from the decision, not from a guess at the tool.
        decision = Decision(status="denied", reason="identity_required", tool="light_control")
        self.assertEqual(fast_path.response_text("light_control", decision),
                         "I need to know who's asking to change that.")

    async def test_a_satellite_hears_its_numbers_as_words(self):
        light, posts, respond = self.light_fixture()
        answer, _ = await self.respond_with("Dim the office light to 40 percent", respond,
                                            satellite="assist_satellite.office")
        self.assertEqual(answer, "Office Lamp is on at forty percent, warm white.")
        self.assertEqual(posts[-1]["brightness_pct"], 40)

    async def test_an_unknown_room_leaves_the_turn_to_the_model(self):
        light, posts, respond = self.light_fixture()
        answer, _ = await self.respond_with("Make the sauna cosier", respond)
        self.assertIsNone(answer)
        self.assertEqual(posts, [])


def test_a_plain_sum_is_answered_without_a_model():
    from biflok import arithmetic
    assert arithmetic.reply("What is six plus four? Give just the number.") == "10."
    assert arithmetic.reply("what is two plus three times four") == "14."
    assert arithmetic.reply("What's 10 divided by 4?") == "2.5."
    assert arithmetic.reply("what is 5 divided by 0") is None
    assert arithmetic.reply("what is the weather like") is None
    assert arithmetic.reply("what is six plus four and why") is None


def test_a_sum_spoken_with_scale_words_is_answered_without_a_model():
    from biflok import arithmetic
    assert arithmetic.reply("what is two hundred and eighty-eight plus one hundred forty-four") == "432."
    assert arithmetic.reply("What is two hundred and eighty-eight plus one hundred forty-four?") == "432."
    assert arithmetic.reply("what is one thousand four hundred and thirty-two minus four hundred") == "1032."
    assert arithmetic.reply("what's three hundred plus a hundred") == "400."
    # One spoken number is read out as itself, and a sentence that is not a sum at all
    # is still left to the model.
    assert arithmetic.reply("what is two hundred and eighty-eight") == "288."
    assert arithmetic.reply("what is the boiler pressure doing") is None


def test_a_sum_asked_for_the_number_only_is_answered():
    from biflok import arithmetic
    assert arithmetic.reply("what is six plus four, give me only the number") == "10."
    assert arithmetic.reply("Whats six and four? Just the number.") == "10."
    assert arithmetic.reply("what is 287 plus 1? Just give me the answer.") == "288."
    # Anything after the sum that is not a request for the number leaves it to the model.
    assert arithmetic.reply("what is six plus four in binary") is None


def test_add_one_to_that_number_builds_on_the_answer_just_given():
    from decimal import Decimal
    from biflok import arithmetic
    assert arithmetic.reply("add one to that number", previous=Decimal(287)) == "288."
    assert arithmetic.reply("add one to that number", previous=Decimal("2.5")) == "3.5."
    # With no answer behind it, the turn is left to the model.
    assert arithmetic.reply("add one to that number") is None


def test_the_last_answer_is_kept_for_that_satellite_for_two_minutes():
    from decimal import Decimal
    from biflok import arithmetic
    room = "assist_satellite.fixture_maths"
    arithmetic.remember(room, Decimal(287), at=100.0)
    assert arithmetic.recalled(room, at=110.0) == Decimal(287)
    assert arithmetic.recalled(room, at=100.0 + arithmetic.ANSWER_MEMORY_SECONDS) == Decimal(287)
    assert arithmetic.recalled(room, at=221.0) is None
    assert arithmetic.recalled("assist_satellite.fixture_kitchen", at=110.0) is None


def test_a_clock_question_is_recognized_and_nothing_else_is():
    for text in ("what time is it", "What's the time?", "what is the time now",
                 "hey Mycroft, what time is it?", "tell me the time please",
                 "hvad er klokken", "What time do we have?"):
        assert fast_path.asked_the_time(text), text
    # A time somewhere else, or something else entirely, needs an answer the clock cannot
    # give on its own.
    for text in ("what time is it in Tokyo", "what time do the shops close",
                 "what is the weather like", "how long is the pasta been in"):
        assert not fast_path.asked_the_time(text), text


def test_the_clock_is_said_with_the_half_of_the_day_it_belongs_to():
    from datetime import datetime
    assert fast_path.clock_reply(datetime(2026, 12, 10, 15, 42)) == "It's 3:42 in the afternoon."
    assert fast_path.clock_reply(datetime(2026, 12, 10, 9, 5)) == "It's 9:05 in the morning."
    assert fast_path.clock_reply(datetime(2026, 12, 10, 19, 0)) == "It's 7:00 in the evening."
    # Midnight is twelve at night, not zero.
    assert fast_path.clock_reply(datetime(2026, 12, 10, 0, 20)) == "It's 12:20 at night."
    assert fast_path.clock_reply(datetime(2026, 12, 10, 12, 1)) == "It's 12:01 in the afternoon."


def test_the_house_time_zone_is_read_and_a_broken_one_falls_back_to_utc():
    from zoneinfo import ZoneInfo
    state = SimpleNamespace(settings=SimpleNamespace(timezone="Europe/Copenhagen"))
    assert fast_path.house_zone(state) == ZoneInfo("Europe/Copenhagen")
    state.settings.timezone = "Not/AZone"
    assert fast_path.house_zone(state) == ZoneInfo("UTC")
    state.settings.timezone = ""
    assert fast_path.house_zone(state) == ZoneInfo("UTC")


class SweepTests(unittest.IsolatedAsyncioTestCase):
    """"Turn off everything but the office" switches off every other lamp, and only those."""

    async def sweep(self, text, lamps, groups=None, areas=None, history=(), bridged=True, decay=False):
        catalog = Catalog()
        catalog.areas = {"office": "light.office", "kitchen": "light.kitchen"}

        @asynccontextmanager
        async def transaction():
            yield SimpleNamespace(scalar=AsyncMock(return_value={"control": {"enabled": True, "mode": "all"}}))

        posts = []
        levels = {}

        def respond(request):
            entity = request.url.path.rsplit("/", 1)[-1]
            if request.method == "POST":
                body = json.loads(request.content)
                entity = body["entity_id"]
                posts.append(entity)
                lamps[entity] = "on" if request.url.path.endswith("turn_on") else "off"
                levels[entity] = round(255 * body.get("brightness_pct", 100) / 100)
            attributes = {"friendly_name": entity}
            if lamps[entity] == "on":
                attributes |= {"brightness": levels.get(entity, 255), "supported_color_modes": ["brightness"]}
            return httpx.Response(200, json={"entity_id": entity, "state": lamps[entity],
                                             "attributes": attributes})

        bridge = BridgeCache()
        bridge.snapshots["fixture"] = (object(), {
            entity: EntityState(state=value, area_id=(areas or {}).get(entity)) for entity, value in lamps.items()})
        state = SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="https://fixture.test", model="fixture"),
                              fast_path_mode="active", tools_enabled=True,
                              tool_selection="decay" if decay else "keywords"),
            router=Router(catalog), bridge=bridge, db=SimpleNamespace(begin=transaction),
            approvals=Approvals(b"fixture"), secret_box=None, configured_tools=[], home_light_aliases={},
            home_light_groups=groups or {},
        )
        turn = SimpleNamespace(turn_id=uuid4(), text=text, area_id=None, conversation_id="chat",
                               bridge_id="fixture" if bridged else None,
                               persona="mycroft", satellite_id=None, device_id=None, agent_id=None,
                               _home_lights=() if bridged else tuple(lamps), history=list(history))
        turn._principal = Principal("fixture", "verified", "matrix", kind="adult")
        spans = []
        with (
            patch("biflok.pipeline.PostgresLedger", return_value=MemoryLedger()),
            patch("biflok.home_control.home_assistant_from_value",
                  return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
            patch("biflok.home_control.client_for", side_effect=lambda settings: httpx.AsyncClient(
                base_url=settings.url, transport=httpx.MockTransport(respond))),
        ):
            answer = await fast_path.respond(
                state, turn, lambda stage, started, outcome: spans.append((stage, outcome)))
        return answer, posts, spans

    async def test_turn_456_leaves_the_office_on(self):
        lamps = {"light.office": "on", "light.kitchen": "on", "light.hall": "on", "light.bathroom": "off"}
        answer, posts, spans = await self.sweep("Lets turn off everything but office", lamps)
        self.assertEqual(sorted(posts), ["light.hall", "light.kitchen"])
        self.assertEqual(lamps["light.office"], "on")
        self.assertEqual(answer, "Everything is off except the office.")
        self.assertIn(("route.fast.light.sweep", "applied"), spans)

    async def test_indicators_floodlights_and_groups_stay_as_they_are(self):
        lamps = {"light.office": "on", "light.kitchen": "on", "light.kitchen_speaker_led_ring": "on",
                 "light.front_door_floodlight": "on", "light.bedroom_s3_screen": "on",
                 "light.zbt_default_lightlink_group": "on"}
        answer, posts, _ = await self.sweep("turn off everything but the office", lamps)
        self.assertEqual(posts, ["light.kitchen"])
        self.assertEqual(answer, "Everything is off except the office.")

    async def test_a_lamp_in_the_kept_room_or_group_stays_on(self):
        lamps = {"light.office": "on", "light.hue_ambiance_lamp_1": "on", "light.wesley": "on",
                 "light.kitchen": "on", "light.living_room": "on", "light.living_room_floor": "on"}
        answer, posts, _ = await self.sweep(
            "turn off everything but the office", lamps,
            groups={"light.office": ("light.hue_ambiance_lamp_1",), "light.living_room": ("light.living_room_floor",)},
            areas={"light.wesley": "office"})
        # The living-room group is left; its member lamp is switched on its own.
        self.assertEqual(sorted(posts), ["light.kitchen", "light.living_room_floor"])

    async def test_turn_530_turns_on_the_room_but_the_ceiling(self):
        lamps = {"light.living_room_ceiling": "off", "light.living_room_floor_lamp_2": "on",
                 "light.wesley": "off", "light.mood_light": "off", "light.lordhugo_switch": "off",
                 "light.living_room_m5atom_co2_sensor_status_led": "off", "light.livingroomfloor": "off",
                 "light.office": "off"}
        answer, posts, spans = await self.sweep(
            "Turn on all the living room lights except the ceiling light", lamps,
            groups={"light.livingroomfloor": ("light.living_room_ceiling", "light.wesley")},
            areas={"light.wesley": "living_room", "light.mood_light": "living_room",
                   "light.lordhugo_switch": "living_room"})
        # The plugs are reached by their area; the ceiling, its group and the sensor LED are not.
        self.assertEqual(sorted(posts), ["light.lordhugo_switch", "light.mood_light", "light.wesley"])
        self.assertEqual(lamps["light.living_room_ceiling"], "off")
        self.assertEqual(answer, "The living room lights are on, except the ceiling.")
        self.assertIn(("route.fast.light.room", "applied"), spans)

    async def test_a_room_sweep_with_an_unknown_exception_goes_to_the_model(self):
        lamps = {"light.living_room_ceiling": "off", "light.wesley": "off"}
        answer, posts, spans = await self.sweep("Turn on all the living room lights except the sauna", lamps,
                                                areas={"light.wesley": "living_room"})
        self.assertIsNone(answer)
        self.assertEqual(posts, [])
        self.assertIn(("route.fast.light.room", "unknown_kept"), spans)

    async def test_an_unknown_room_changes_nothing_and_leaves_it_to_the_model(self):
        lamps = {"light.office": "on", "light.kitchen": "on"}
        answer, posts, spans = await self.sweep("Turn off all the lights except the sauna", lamps)
        self.assertEqual(posts, [])
        self.assertIsNone(answer)
        self.assertIn(("route.fast.light.sweep", "unknown_room"), spans)

    async def test_turn_542_sets_the_bedroom_brightness_with_a_tool(self):
        lamps = {"light.bedroom_light_light": "off", "light.office": "off"}
        answer, posts, spans = await self.sweep("Set the bedroom brightness to maximum.", lamps,
                                                areas={"light.bedroom_light_light": "bedroom"})
        self.assertEqual(posts, ["light.bedroom_light_light"])
        self.assertEqual(answer, "The bedroom light is at full brightness.")
        self.assertIn(("route.fast.light.level", "applied"), spans)

    async def test_kitchen_lights_to_forty_percent_sets_every_kitchen_lamp(self):
        lamps = {"light.kitchen": "off", "light.kitchen_strip": "off", "light.office": "off"}
        answer, posts, spans = await self.sweep("turn the kitchen lights up to 40%", lamps)
        self.assertEqual(sorted(posts), ["light.kitchen", "light.kitchen_strip"])
        self.assertEqual(answer, "The kitchen lights are at 40 percent.")

    async def test_turn_490_turns_on_every_lamp(self):
        lamps = {"light.office": "on", "light.kitchen": "off", "light.hall": "off",
                 "light.kitchen_speaker_led_ring": "off"}
        answer, posts, spans = await self.sweep("Turn on all the lights, please.", lamps)
        self.assertEqual(sorted(posts), ["light.hall", "light.kitchen"])
        self.assertEqual(answer, "All the lights are on.")
        self.assertIn(("route.fast.light.sweep", "applied"), spans)

    async def test_turn_460_do_it_again_repeats_the_sweep(self):
        from types import SimpleNamespace as Said
        lamps = {"light.office": "on", "light.kitchen": "on", "light.hall": "off"}
        history = [Said(role="user", content="Lets turn off everything but office"),
                   Said(role="assistant", content="Everything is off except the office.")]
        answer, posts, _ = await self.sweep("Looks good, please do it again", lamps, history=history)
        self.assertEqual(posts, ["light.kitchen"])
        self.assertEqual(answer, "Everything is off except the office.")

    async def test_turn_459_a_lamp_already_off_is_not_asked_again(self):
        # No snapshot says the lamp is off, so the tool reads it and sends nothing.
        lamps = {"light.office": "on", "light.kids_night_light": "off"}
        answer, posts, spans = await self.sweep("turn off everything but the office", lamps, bridged=False)
        self.assertEqual(posts, [])
        self.assertEqual(answer, "Everything is off except the office.")

    async def test_all_the_lights_off_takes_every_lamp(self):
        lamps = {"light.office": "on", "light.kitchen": "on"}
        answer, posts, _ = await self.sweep("switch every light off", lamps)
        self.assertEqual(sorted(posts), ["light.kitchen", "light.office"])
        self.assertEqual(answer, "All the lights are off.")

    async def test_decay_records_a_successful_batch_without_inheriting_one_of_its_targets(self):
        lamps = {"light.office": "on", "light.kitchen": "on"}
        with patch("biflok.fast_path.pipeline.record_light_results",
                   wraps=pipeline.record_light_results) as record:
            answer, posts, _ = await self.sweep("switch every light off", lamps, decay=True)
        self.assertEqual(answer, "All the lights are off.")
        self.assertEqual(sorted(posts), ["light.kitchen", "light.office"])
        state, turn, decisions = record.call_args.args
        self.assertEqual([decision.status for decision in decisions], ["applied", "applied"])
        item = pipeline.tool_decay_store(state).items[pipeline.tool_decay_key(turn)]
        self.assertIn("light_control", item.tools)
        self.assertIsNone(item.light_entity)


def test_a_repeat_stands_for_the_request_before_it():
    from types import SimpleNamespace as Said
    from biflok.home_control import light_request
    history = [Said(role="user", content="Turn off the kitchen light"), Said(role="assistant", content="Done.")]
    assert light_request("do it again", history) == "Turn off the kitchen light"
    assert light_request("Same again, please.", history) == "Turn off the kitchen light"
    assert light_request("Turn on the hall light", history) == "Turn on the hall light"
    assert light_request("what again?", history) == "what again?"
    assert light_request("do it again", []) == "do it again"


def test_whole_house_phrasings():
    from biflok.home_control import light_commands, sweep_request
    assert sweep_request("Turn on all the lights, please.") == ("on", None)
    assert sweep_request("switch all of the lamps off") == ("off", None)
    assert sweep_request("Turn off everything but office") == ("off", "office")
    assert sweep_request("Turn on the kitchen lights") is None
    assert light_commands("Turn on all the lights, please.") == []


def test_sweep_phrasings():
    from biflok.home_control import sweep_exclusion
    assert sweep_exclusion("Lets turn off everything but office") == "office"
    assert sweep_exclusion("Please switch all the lights off except for the kids room.") == "kids room"
    assert sweep_exclusion("turn everything off apart from the living room lights") == "living room"
    assert sweep_exclusion("turn off the kitchen") is None
    assert sweep_exclusion("turn off everything but office if nobody is home") is None
    # Turn 458: a lead-in before the command.
    assert sweep_exclusion("Trying this again: Lets turn off everything but office") == "office"
    assert sweep_exclusion("If nobody is home: turn off everything but office") is None


def test_a_lead_in_never_carries_a_condition_or_a_negation():
    from biflok.home_control import light_commands
    assert light_commands("Okay \u2014 turn off the kitchen")[0].target == "the kitchen"
    assert light_commands("If it is dark: turn on the hall") == []
    assert light_commands("Do not: turn off the kitchen") == []


class TimerReadTests(unittest.TestCase):
    def read(self, data):
        return fast_path.response_text("timers.list", Decision(status="read", tool="timers.list", data=data))

    def test_a_bare_time_left_question_reads_the_timers(self):
        from biflok.routing.engine import fast_candidate
        for text in ("how much time left", "how long is left", "how much time do i have left",
                     "how much time is left on the timer"):
            candidate = fast_candidate(text, "kitchen", Catalog())
            self.assertEqual(candidate and candidate.operation, "timer.read", text)
        self.assertIsNone(fast_candidate("how much time is left in the game", "kitchen", Catalog()))

    def test_a_timer_that_just_rang_is_named_instead_of_nothing(self):
        from datetime import datetime, timedelta, timezone
        rang = (datetime.now(timezone.utc) - timedelta(minutes=3, seconds=5)).isoformat()
        self.assertEqual(self.read({"timers": [], "finished": {
            "timer_id": 21, "label": "Timer", "duration_seconds": 600, "went_off_at": rang}}),
            "Your 10-minute timer went off 3 minutes 5 seconds ago.")
        self.assertEqual(self.read({"timers": [], "finished": {
            "timer_id": 15, "label": "pasta", "duration_seconds": 60,
            "went_off_at": datetime.now(timezone.utc).isoformat()}}),
            "Your pasta timer went off just now.")
        self.assertEqual(self.read({"timers": []}), "You don't have any timers running.")

    def test_time_left_is_spoken_in_minutes(self):
        from datetime import datetime, timedelta, timezone
        due = (datetime.now(timezone.utc) + timedelta(minutes=4, seconds=20, milliseconds=400)).isoformat()
        self.assertEqual(self.read({"timers": [{"timer_id": 21, "label": "Timer", "due_at": due}]}),
                         "The timer has 4 minutes 20 seconds left.")


def test_aloud_handles_a_turn_without_a_satellite_id():
    assert fast_path.aloud(SimpleNamespace(), "40 percent") == "40 percent"


def test_room_playback_dispatches_without_a_routing_candidate():
    state = SimpleNamespace(settings=SimpleNamespace(fast_path_mode="active"))
    turn = SimpleNamespace(area_id="office", satellite_id="office", text="What's playing here?")
    player = SimpleNamespace(area="Office", state="playing", title="Blue in Green", artist=None)
    fast_path.now_playing.publish(state, [player])
    with patch.object(fast_path, "match_intent", return_value=(None, None)) as match:
        reply = asyncio.run(fast_path.respond(state, turn, lambda *args: None))
    assert reply == "Blue in Green."
    match.assert_not_called()


def test_local_playback_question_requires_one_fresh_player_in_the_room():
    from types import SimpleNamespace

    state = SimpleNamespace()
    turn = SimpleNamespace(area_id="office", text="What’s playing in here?")
    office = SimpleNamespace(area="Office", state="playing", title="Blue in Green", artist="Miles Davis")
    kitchen = SimpleNamespace(area="Kitchen", state="playing", title="Another track", artist=None)
    stages = []
    record = lambda stage, started, outcome: stages.append((stage, outcome))

    fast_path.now_playing.publish(state, [office, kitchen])
    assert fast_path.room_playback_reply(state, turn, "active", record, 0) == "Blue in Green by Miles Davis."
    assert fast_path.room_playback_reply(state, turn, "shadow", record, 0) is None
    assert stages == [("route.fast.media.now_playing", "ok"), ("route.fast.media.now_playing", "observed")]

    for players in ([kitchen], [office, office]):
        fast_path.now_playing.publish(state, players)
        assert fast_path.room_playback_reply(state, turn, "active", record, 0) is None

    fast_path.now_playing.publish(state, [office])
    turn.text = "What's playing in here and who produced it?"
    assert fast_path.room_playback_reply(state, turn, "active", record, 0) is None
    turn.text = "What's playing here?"
    state.now_playing.read_at -= fast_path.now_playing.STALE_SECONDS + 1
    assert fast_path.room_playback_reply(state, turn, "active", record, 0) is None


def test_timer_extension_uses_scheduling_owner_and_disambiguates(monkeypatch):
    async def scenario():
        state = SimpleNamespace(db=object(), settings=SimpleNamespace(tools_enabled=True))
        turn = SimpleNamespace(
            text="Add two minutes", satellite_id="assist_satellite.office", area_id="office",
            previous_assistant_reply="Biflok timer twelve is scheduled.",
        )
        monkeypatch.setattr(fast_path.pipeline, "scheduling_owner", lambda *_: "owner")
        extend = AsyncMock(side_effect=[(object(), False), (None, True), (object(), False)])
        monkeypatch.setattr(fast_path, "JobQueue", lambda _: SimpleNamespace(extend_timer=extend))
        record = lambda *_: None

        assert "added 2 minutes" in await fast_path.extend_timer_reply(state, turn, "active", record, 0)
        extend.assert_awaited_once_with(
            "owner", 120, timer_id=None, satellite="assist_satellite.office", area="office",
        )
        turn.previous_assistant_reply = "Your oven is heating."
        assert await fast_path.extend_timer_reply(state, turn, "active", record, 0) is None
        turn.text = "Add two minutes to the timer"
        assert "Which timer" in await fast_path.extend_timer_reply(state, turn, "active", record, 0)
        turn.text = "Add two minutes to timer 12"
        assert "added 2 minutes" in await fast_path.extend_timer_reply(state, turn, "active", record, 0)
        assert extend.await_args.kwargs["timer_id"] == 12

    asyncio.run(scenario())


def test_timer_duration_followup_requires_the_immediate_timer_exchange():
    prompt = fast_path.TIMER_DURATION_PROMPT
    turn = SimpleNamespace(
        text="Ten minutes", satellite_id="assist_satellite.office", previous_assistant_reply=prompt,
        history=[
            SimpleNamespace(role="user", content="Set a timer."),
            SimpleNamespace(role="assistant", content=prompt),
        ],
    )
    candidate = fast_path.timer_duration_followup(turn)
    assert candidate.operation == "timer.create"
    assert fast_path.tool_call(candidate) == ("timers.start", {"label": "Timer", "duration_seconds": 600})

    turn.history[0].content = "Could you please set a timer for me?"
    turn.text = "I'd like it to run for ten minutes, please."
    assert fast_path.timer_duration_followup(turn).parameters == {"duration_seconds": 600}

    turn.text = "Ten minutes and turn off the lights"
    assert fast_path.timer_duration_followup(turn) is None
    turn.text = "Ten minutes"
    turn.previous_assistant_reply = "How long have you been cooking?"
    assert fast_path.timer_duration_followup(turn) is None
    turn.previous_assistant_reply = prompt
    turn.history = []
    assert fast_path.timer_duration_followup(turn) is None


def test_turn_1187_a_self_correction_keeps_only_what_was_meant():
    from biflok.home_control import light_request

    cases = {
        "Turn on the Wisley... no, turn off the Wisley lamp.": "turn off the Wisley lamp.",
        "Turn on the kitchen light, sorry, the hallway light": "Turn on the hallway light",
        "No, turn off the lamp": "turn off the lamp",
        "Turn on the lamp no, turn it off": "turn it off",
        "Turn off the TV no matter what": "Turn off the TV no matter what",
        "Turn on the light": "Turn on the light",
    }
    for said, meant in cases.items():
        assert light_request(said, []) == meant, said


class HouseTurnTests(unittest.IsolatedAsyncioTestCase):
    """Device commands replayed through direct_reply: scripts, references and compound requests."""

    SCRIPTS = {
        "script.cinema_on": ("Cinema ON", ("Movies watching on", "Tv on", "Turn TV on")),
        "script.cinema_off": ("Cinema OFF", ("Tv off", "Turn TV off")),
    }

    async def reply(self, text, *, history=(), satellite="assist.living_room", scripts=True, mode="active",
                    previous_reply=None):
        from biflok import conversation
        from biflok.conversation import Turn, TurnTrace
        from biflok.home_scripts import Script

        fixture = self.fixture
        state = SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="https://fixture.test", model="fixture"),
                              fast_path_mode=mode, tools_enabled=True, tool_selection="decay"),
            db=SimpleNamespace(begin=self.transaction, connect=self.transaction), bridge=BridgeCache(),
            router=Router(Catalog()), approvals=Approvals(b"fixture"), secret_box=None, configured_tools=[],
            home_light_aliases={"kids room ceiling light": "light.kids_room_ceiling",
                                "kids night light": "light.kids_night_light", "hall light": "light.hall"},
            home_light_areas={"light.kids_room_ceiling": "Kids room", "light.kids_night_light": "Kids room"},
            home_light_groups={},
        )
        turn = Turn(text=text, conversation_id="voice-1", satellite_id=satellite, history=list(history),
                    previous_assistant_reply=previous_reply)
        turn._principal = Principal(None, "household", "satellite", shared=True) if satellite else \
            Principal("hugo", "verified", "console_user", kind="adult")
        turn._home_lights = ("light.kids_room_ceiling", "light.kids_night_light", "light.hall")
        if scripts:
            turn._home_scripts = {entity: Script(entity, name, aliases)
                                  for entity, (name, aliases) in self.SCRIPTS.items()}
        trace = TurnTrace()
        real_client = __import__("biflok.home_control", fromlist=["client_for"]).client_for
        with (
            patch("biflok.pipeline.PostgresLedger", return_value=MemoryLedger()),
            patch("biflok.home_control.home_assistant_from_value",
                  return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
            patch("biflok.home_scripts.home_assistant_from_value",
                  return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
            patch("biflok.home_control.client_for", side_effect=lambda settings: real_client(
                settings, transport=httpx.MockTransport(fixture.respond))),
            patch("biflok.home_scripts.client_for", side_effect=lambda settings: real_client(
                settings, transport=httpx.MockTransport(fixture.respond))),
        ):
            answer = await conversation.direct_reply(turn, state, trace, True)
        return answer, [(stage["stage"], stage["outcome"]) for stage in trace.spans]

    def setUp(self):
        from test_home_control import Fixture

        @asynccontextmanager
        async def transaction():
            yield SimpleNamespace(scalar=AsyncMock(return_value={"control": {"enabled": True, "mode": "all"}}))

        self.transaction = transaction
        self.fixture = Fixture()
        fixture = self.fixture
        fixture.states |= {"input_boolean.tv": "off", "light.kids_room_ceiling": "on", "light.kids_night_light": "on"}
        fixture.names |= {"input_boolean.tv": "TV", "light.kids_room_ceiling": "Kids room ceiling light",
                          "light.kids_night_light": "Kids night light"}
        for lamp in ("light.kids_room_ceiling", "light.kids_night_light"):
            fixture.attributes[lamp] = {"brightness": 255, "supported_color_modes": ["brightness"]}
        fixture.states |= {"script.cinema_on": "off", "script.cinema_off": "off"}
        fixture.names |= {"script.cinema_on": "Cinema ON", "script.cinema_off": "Cinema OFF"}

    async def test_turn_1913_turn_on_the_tv_runs_the_cinema_not_the_helper(self):
        answer, spans = await self.reply("Turn on the TV.")
        self.assertEqual(answer, "Turning on the TV.")
        self.assertEqual(self.fixture.posts, [{"entity_id": "script.cinema_on"}])
        self.assertEqual(self.fixture.states["input_boolean.tv"], "off")
        self.assertIn(("route.fast.script", "applied"), spans)

    async def test_a_script_is_answered_in_the_words_of_the_request(self):
        from biflok.home_scripts import Script
        fan = Script("script.fan_on", "Fan ON")
        for request, answer in (("turn the fan on please", "Turning on the fan"), ("Turn on my fan.", "Turning on your fan"),
                                ("Could you turn on the fan?", "Turning on the fan"), ("Fan on", "Fan ON started")):
            self.assertEqual(fast_path.switching(request, fan), answer, request)

    async def test_the_tv_script_is_never_called_by_its_own_name(self):
        for request, answer in (("Turn on the cinema", "Turning on the TV."), ("Cinema on", "Turning on the TV."),
                                ("TV on please", "Turning on the TV."), ("Cinema off", "Turning off the TV."),
                                ("Turn off TV", "Turning off the TV.")):
            with self.subTest(request=request):
                self.assertEqual((await self.reply(request))[0], answer)

    async def test_a_lamp_named_after_the_tv_never_runs_the_cinema(self):
        for text in ("Turn on the TV light", "turn on the tv lamp", "turn the TV room ceiling light on",
                     "Turn off the lights in the TV room", "Switch off the TV backlight"):
            with self.subTest(text=text):
                _, spans = await self.reply(text)
                self.assertNotIn({"entity_id": "script.cinema_on"}, self.fixture.posts)
                self.assertNotIn({"entity_id": "script.cinema_off"}, self.fixture.posts)
                self.assertFalse([span for span in spans if span[0] == "route.fast.script"])

    async def test_the_script_fast_path_keeps_to_fast_path_mode(self):
        answer, spans = await self.reply("Turn on the TV.", mode="shadow")
        self.assertNotEqual(answer, "Turning on the TV.")
        self.assertNotIn({"entity_id": "script.cinema_on"}, self.fixture.posts)
        self.assertIn(("route.fast.script", "observed"), spans)
        answer, spans = await self.reply("Turn on the TV.", mode="off")
        self.assertNotEqual(answer, "Turning on the TV.")
        self.assertNotIn({"entity_id": "script.cinema_on"}, self.fixture.posts)
        self.assertFalse([span for span in spans if span[0] == "route.fast.script"])

    async def test_a_referred_command_the_house_cannot_place_is_marked_referred(self):
        from biflok import conversation, home_control
        unresolved = home_control.Unresolved("No light named sauna lamp was found.")
        self.assertTrue(conversation.referred(unresolved, "Turn off the sauna lamp", "turn it off").referred)
        self.assertFalse(conversation.referred(unresolved, "turn it off", "turn it off").referred)
        self.assertEqual(conversation.referred("Done.", "Turn off the sauna lamp", "turn it off"), "Done.")

    async def test_without_scripts_the_tv_helper_is_never_switched_by_name(self):
        answer, _ = await self.reply("Turn on the TV.", scripts=False)
        self.assertEqual(answer, "I couldn't find that entity in Home Assistant.")
        self.assertEqual(self.fixture.posts, [])
        # Its entity ID still reaches it.
        answer, _ = await self.reply("turn on input_boolean.tv", scripts=False)
        self.assertEqual(answer, "TV is on.")

    async def test_turn_1412_turn_it_off_after_maybe_tv_runs_the_cinema_off(self):
        from biflok.conversation import HistoryMessage
        history = [HistoryMessage(role="user", content="Turn off the. No, wait. Never mind. TV? Maybe TV?"),
                   HistoryMessage(role="assistant", content="Nothing's changed then — TV's still on, nothing to do.")]
        answer, _ = await self.reply("Turn it off.", history=history)
        self.assertEqual(answer, "Turning off the TV.")
        self.assertEqual(self.fixture.posts, [{"entity_id": "script.cinema_off"}])

    async def test_turn_2170_please_turn_it_off_then_switches_the_ceiling(self):
        from biflok.conversation import HistoryMessage
        history = [HistoryMessage(role="user", content="Turn off the kids room ceiling though"),
                   HistoryMessage(role="assistant", content="The house reads it still at full brightness.")]
        self.fixture.names["light.kids_room_ceiling"] = "Kids room ceiling"
        answer, _ = await self.reply("Please turn it off then.", history=history)
        self.assertEqual(answer, "Kids room ceiling is off.")
        self.assertEqual(self.fixture.states["light.kids_room_ceiling"], "off")
        self.assertEqual(self.fixture.states["light.kids_night_light"], "on")

    async def test_turn_1551_yes_please_switches_every_light_off(self):
        from biflok.conversation import HistoryMessage
        from test_home_control import PARTY_MODE
        history = [HistoryMessage(role="user", content="how is everything at home?"),
                   HistoryMessage(role="assistant", content=PARTY_MODE)]
        answer, spans = await self.reply("yes please", history=history, satellite=None)
        self.assertEqual(answer, "All the lights are off.")
        for lamp in ("light.kids_room_ceiling", "light.kids_night_light", "light.hall"):
            self.assertEqual(self.fixture.states[lamp], "off", lamp)
        self.assertIn(("route.fast.light.sweep", "applied"), spans)

    async def test_yeah_thanks_after_the_offer_changes_nothing(self):
        from biflok.conversation import HistoryMessage
        from test_home_control import PARTY_MODE
        history = [HistoryMessage(role="user", content="how is everything at home?"),
                   HistoryMessage(role="assistant", content=PARTY_MODE)]
        answer, _ = await self.reply("yeah thanks", history=history, satellite=None)
        self.assertIsNone(answer)
        self.assertEqual(self.fixture.posts, [])

    async def test_turn_1895_the_tv_off_and_the_nightlight_to_twenty(self):
        answer, spans = await self.reply("Turn off the TV and also set the kids' nightlight to 20%.")
        self.assertEqual(answer, "Turning off the TV; Kids night light at twenty percent.")
        self.assertEqual(self.fixture.posts[0], {"entity_id": "script.cinema_off"})
        self.assertEqual(self.fixture.posts[1]["entity_id"], "light.kids_night_light")
        self.assertEqual(self.fixture.posts[1]["brightness_pct"], 20)
        self.assertEqual(self.fixture.states["light.kids_room_ceiling"], "on")
        self.assertIn(("route.fast.house.sequence", "applied"), spans)

    async def test_turn_2168_the_room_light_off_then_the_night_light_to_twenty(self):
        answer, _ = await self.reply("Turn off the light in the kids room and then set the night light in the "
                                     "kids room to 20% brightness.", satellite=None)
        self.assertEqual(answer, "Kids room ceiling light off; Kids night light at 20 percent.")
        self.assertEqual(self.fixture.states["light.kids_room_ceiling"], "off")
        self.assertEqual(self.fixture.states["light.kids_night_light"], "on")
        self.assertEqual(self.fixture.attributes["light.kids_night_light"]["brightness"], 51)

    async def test_two_scripts_named_alike_go_to_the_model(self):
        self.SCRIPTS = {**HouseTurnTests.SCRIPTS, "script.bedroom_tv_on": ("Bedroom TV", ("Tv on",))}
        answer, spans = await self.reply("Turn on the TV.")
        self.assertIsInstance(answer, __import__("biflok.home_control", fromlist=["Unresolved"]).Unresolved)
        self.assertIn("Cinema ON", answer.reason)
        self.assertEqual(self.fixture.posts, [])
        self.assertIn(("route.fast.script", "ambiguous"), spans)

    async def test_a_compound_with_a_clause_the_house_cannot_place_writes_nothing(self):
        answer, spans = await self.reply("Turn off the TV and also set the sauna to 20%.")
        self.assertIsNone(answer)
        self.assertEqual(self.fixture.posts, [])
        self.assertIn(("route.fast.house.sequence", "unplaced"), spans)
