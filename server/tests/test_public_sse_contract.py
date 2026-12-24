"""The frozen SSE contract of the conversation routes.

Every frame here is built by ``conversation.event`` and read by the console, the Home
Assistant integration and the lab. This file pins what SOL-8 froze: the negotiation on
``Accept``, the stream's headers, UTF-8 frames, ``delta`` then exactly one terminal ``done``
or ``error`` and nothing after it, a progress delta that says so, and the fields the
terminal event carries.

``POST /v1/converse`` exercises the shared ``conversation.stream_turn``; ``/admin/api/test``
and ``/admin/api/me/chat`` cover the two wrappers around it. Nothing here reaches a model
provider, a database, Home Assistant or the network: the app is assembled without its
lifespan, the three reads a turn makes are answered from memory, the model is a stub, and a
transport that fails the test stands in for the network.
"""

import asyncio
from contextlib import contextmanager
import json
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID

import httpx

from biflok import auth, conversation, llm, overview
from biflok.api import create_app
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation_settings import ConversationSettings
from biflok.identity import Principal
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.routing.live import StaticRouting

KEY = "fixture"
TRACE_ID = 7
TERMINAL = {"done", "error"}
DONE_REQUIRED = {"turn_id", "conversation_id", "silent", "continue_conversation", "trace_id"}
DONE_OPTIONAL = {"earcon", "volume", "followup_window_s", "sound_effect", "sound_effect_intro"}
MODEL_DOWN = {"message": "Conversation model unavailable"}
ADMIN = {"username": "fixture", "role": "admin"}
SIGNED_IN = {"username": "fixture", "role": "viewer"}
ADULT = Principal("fixture", "verified", "console", kind="adult")


def answering(*parts):
    """A model stub that answers with these parts."""

    async def model(client, settings, messages, record, *, deadline=None):
        for part in parts:
            yield part

    return model


def unreachable(test):
    """A transport that fails the test: no turn in this file may leave the process."""
    async def transport(request):
        test.fail(f"a turn reached the network: {request.url}")

    return transport


class SseContract(unittest.IsolatedAsyncioTestCase):
    """One app per test, assembled without its lifespan and with nothing behind it."""

    preferences = ConversationSettings()

    def build(self, *, preferences=None, **settings) -> object:
        app = create_app()
        state = app.state
        state.db = None
        state.bridge = BridgeCache()
        state.configured_tools = []
        state.settings = Settings(
            api_key=KEY, primary=Backend(url="http://model.test/v1", model="fixture"), **settings,
        )
        self.preferences = preferences or ConversationSettings()
        self.saved = {}
        self.addAsyncCleanup(self.close_client)
        self.client = None
        return app

    async def close_client(self):
        if self.client is not None:
            await self.client.aclose()

    def provider(self, app, handler=None) -> httpx.AsyncClient:
        """The app's only HTTP client: a mock transport, never a socket."""
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(handler or unreachable(self)))
        app.state.client = self.client
        return self.client

    @contextmanager
    def offline(self):
        """The reads a turn makes, answered from memory, and Home Assistant off-limits."""

        async def save_trace(engine, payload, spans):
            self.saved.update(payload)
            return TRACE_ID

        with (
            patch("biflok.db.active_config", AsyncMock(return_value={"id": 1, "system_prompt": "Speak briefly."})),
            patch("biflok.db.save_trace", save_trace),
            patch("biflok.conversation_settings.get", AsyncMock(return_value=(self.preferences, None))),
            patch("biflok.conversation.home_control.reply",
                  AsyncMock(side_effect=AssertionError("a turn reached Home Assistant"))),
        ):
            yield

    async def post(self, app, path: str, body: dict, headers: dict | None = None) -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="https://biflok.test") as api:
            return await api.post(path, json=body, headers=headers or {})

    def stream(self, response: httpx.Response) -> list[tuple[str, dict]]:
        """The frames of a stream, parsed the way the clients read them."""
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "text/event-stream; charset=utf-8")
        self.assertEqual(response.headers["x-accel-buffering"], "no")
        self.assertEqual(response.headers["cache-control"], "no-store")
        body = response.content.decode("utf-8")
        self.assertTrue(body.endswith("\n\n"), body)
        received = []
        for block in body[:-2].split("\n\n"):
            lines = block.split("\n")
            self.assertEqual(len(lines), 2, block)      # an event name and its data, nothing else
            self.assertTrue(lines[0].startswith("event: "), block)
            self.assertTrue(lines[1].startswith("data: "), block)
            kind = lines[0].removeprefix("event: ")
            self.assertIn(kind, {"delta", "done", "error"}, block)
            data = json.loads(lines[1].removeprefix("data: "))
            self.assertIsInstance(data, dict, block)
            received.append((kind, data))
        self.assertTrue(received, "the stream carried no frame")
        terminals = [index for index, (kind, _) in enumerate(received) if kind in TERMINAL]
        self.assertEqual(len(terminals), 1, received)                 # exactly one terminal frame
        self.assertEqual(terminals[0], len(received) - 1, received)   # and no frame after it
        for kind, data in received[:-1]:
            self.assertEqual(kind, "delta", received)
            self.assertIn("text", data)
            self.assertIsInstance(data["text"], str)
        return received

    def assert_done(self, data: dict, **expected) -> dict:
        """A terminal ``done``: its frozen keys, its documented options, and their types."""
        self.assertTrue(DONE_REQUIRED <= set(data) <= DONE_REQUIRED | DONE_OPTIONAL, data)
        UUID(data["turn_id"])
        self.assertIsInstance(data["silent"], bool)
        self.assertIsInstance(data["continue_conversation"], bool)
        self.assertTrue(data["conversation_id"] is None or isinstance(data["conversation_id"], str), data)
        self.assertIn(data["trace_id"], (None, TRACE_ID))
        if "earcon" in data:
            self.assertIsInstance(data["earcon"], str)
        if "volume" in data:
            self.assertIsInstance(data["volume"], float)
        if "followup_window_s" in data:
            self.assertIsInstance(data["followup_window_s"], int)
        if "sound_effect" in data:
            self.assertIsInstance(data["sound_effect"], str)
        if "sound_effect_intro" in data:
            self.assertIsInstance(data["sound_effect_intro"], str)
        for key, value in expected.items():
            self.assertEqual(data[key], value, data)
        return data


class ConverseContractTests(SseContract):
    """``POST /v1/converse``: the shared stream, its negotiation and its four scenarios."""

    async def test_a_request_without_the_sse_header_still_gets_a_json_reply(self):
        app = self.build()
        self.provider(app)
        with (self.offline(), patch("biflok.conversation.answer", AsyncMock(return_value="Hi. There."))):
            response = await self.post(app, "/v1/converse", {"text": "Hello there."},
                                       {"Authorization": f"Bearer {KEY}"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertEqual(response.headers["cache-control"], "no-store")
        reply = response.json()
        self.assertEqual((reply["text"], reply["silent"], reply["earcon"], reply["volume"]),
                         ("Hi. There.", False, None, None))
        UUID(reply["turn_id"])
        self.assertIsNone(reply["conversation_id"])
        self.assertNotIn("event:", response.text)

    async def test_the_accept_header_decides_between_json_and_a_stream(self):
        app = self.build()
        self.provider(app)
        with (
            self.offline(),
            patch("biflok.conversation.answer", AsyncMock(return_value="Hi. There.")),
            patch("biflok.conversation.stream_answer", answering("Hi. There.")),
        ):
            streamed = await self.post(app, "/v1/converse", {"text": "Hello there."}, {
                "Authorization": f"Bearer {KEY}",
                "Accept": "application/json, TEXT/EVENT-STREAM;q=0.9",
            })
            plain = await self.post(app, "/v1/converse", {"text": "Hello there."},
                                    {"Authorization": f"Bearer {KEY}", "Accept": "*/*"})
        self.assertEqual(self.stream(streamed)[-1][0], "done")
        self.assertEqual(plain.headers["content-type"], "application/json")
        self.assertEqual(plain.json()["text"], "Hi. There.")

    async def test_a_normal_answer_sends_progress_then_its_text_then_one_done(self):
        app = self.build(preferences=ConversationSettings(hold_after_seconds=.01))
        self.provider(app)
        seen = {}

        async def make_hold(state, settings, activity, language, record, handoff=False):
            seen["activity"] = activity
            return "Checking the bin day, one moment."

        async def model(client, settings, messages, record, *, deadline=None):
            # The reply waits until the hold has left the turn, so the frame order is fixed.
            for _ in range(400):
                activity = seen.get("activity")
                if activity is not None and any(entry.get("played") for entry in activity.log):
                    break
                await asyncio.sleep(.005)
            else:
                self.fail("the progress update never reached the stream")
            yield "Blåbærene står på køkkenbordet."
            yield " God weekend."

        with (self.offline(), patch("biflok.conversation.stream_answer", model),
              patch("biflok.hold.generate", make_hold)):
            response = await self.post(app, "/v1/converse",
                                       {"text": "Where are the blueberries, and is it the weekend?"},
                                       {"Authorization": f"Bearer {KEY}", "Accept": "text/event-stream"})
        received = self.stream(response)
        progress = [data for kind, data in received if kind == "delta" and "phase" in data]
        answer = [data for kind, data in received if kind == "delta" and "phase" not in data]
        self.assertTrue(progress, received)
        self.assertEqual(set(progress[0]), {"text", "phase"})
        self.assertEqual(progress[0]["phase"], "progress")
        self.assertTrue(progress[0]["text"].endswith(" "))   # a chat client gets a plain space
        self.assertEqual(answer, [{"text": "Blåbærene står på køkkenbordet."},
                                  {"text": " God weekend."}])
        self.assertEqual(received[-1][0], "done")
        done = self.assert_done(received[-1][1], silent=False, continue_conversation=False,
                                trace_id=TRACE_ID)
        self.assertNotIn("earcon", done)
        self.assertNotIn("volume", done)
        self.assertNotIn("sound_effect", done)
        # UTF-8 on the wire, not \u escapes.
        self.assertIn("Blåbærene", response.text)
        self.assertNotIn("\\u00", response.text)
        self.assertEqual(self.saved["outcome"], "ok")

    async def test_a_silent_turn_streams_its_done_and_nothing_else(self):
        app = self.build(conversation_routing=True)
        app.state.live_routing = StaticRouting(Router(Catalog()))
        self.provider(app)
        body = {"text": "um", "satellite_id": "assist_satellite.office"}
        with (
            self.offline(),
            patch("biflok.conversation.stream_answer",
                  AsyncMock(side_effect=AssertionError("a gate-silent turn reached the model"))),
            patch("biflok.conversation.answer",
                  AsyncMock(side_effect=AssertionError("a gate-silent turn reached the model"))),
        ):
            streamed = await self.post(app, "/v1/converse", body,
                                       {"Authorization": f"Bearer {KEY}", "Accept": "text/event-stream"})
            plain = await self.post(app, "/v1/converse", body, {"Authorization": f"Bearer {KEY}"})
        received = self.stream(streamed)
        self.assertEqual([kind for kind, _ in received], ["done"])
        done = self.assert_done(received[0][1], silent=True, continue_conversation=False, trace_id=None)
        self.assertIsNone(done["conversation_id"])
        self.assertNotIn("earcon", done)
        self.assertTrue(plain.json()["silent"])
        self.assertEqual(plain.json()["text"], "")

    async def test_a_model_failure_ends_the_stream_with_one_error(self):
        app = self.build()
        self.provider(app)

        async def broken(client, settings, messages, record, *, deadline=None):
            raise llm.ModelError("transport_error", retryable=True)
            yield  # pragma: no cover - the generator raises before it yields

        async def broken_answer(*args, **kwargs):
            raise llm.ModelError("transport_error", retryable=True)

        with (
            self.offline(),
            patch("biflok.conversation.stream_answer", broken),
            patch("biflok.conversation.answer", broken_answer),
        ):
            streamed = await self.post(app, "/v1/converse", {"text": "Any news?"},
                                       {"Authorization": f"Bearer {KEY}", "Accept": "text/event-stream"})
            plain = await self.post(app, "/v1/converse", {"text": "Any news?"},
                                    {"Authorization": f"Bearer {KEY}"})
        received = self.stream(streamed)
        self.assertEqual([kind for kind, _ in received], ["delta", "error"])
        self.assertEqual(received[0][1], {"text": conversation.MODEL_DOWN})
        self.assertEqual(received[1][1], {**MODEL_DOWN, "trace_id": TRACE_ID})   # message and trace_id kept
        self.assertEqual(plain.status_code, 502)
        self.assertEqual(plain.json()["detail"], {**MODEL_DOWN, "trace_id": TRACE_ID})
        self.assertEqual(self.saved["outcome"], "model_error")

    async def test_a_failure_after_answer_text_is_never_replayed_through_fallback(self):
        app = self.build(fallback=Backend(url="http://fallback.test/v1", model="fixture"))
        asked = []

        def provider(request):
            asked.append(request.url.host)
            if request.url.host == "model.test":
                # The answer stops mid-stream: no finish_reason and no [DONE].
                part = {"choices": [{"delta": {"content": "The bin lorry comes on Thursday."}}]}
                return httpx.Response(200, text="data: " + json.dumps(part) + "\n\n",
                                      headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "The fallback answered."}}]})

        self.provider(app, provider)
        with self.offline():
            response = await self.post(app, "/v1/converse", {"text": "When is the bin lorry coming?"},
                                       {"Authorization": f"Bearer {KEY}", "Accept": "text/event-stream"})
        received = self.stream(response)
        self.assertEqual(asked, ["model.test"])      # the fallback was never asked
        self.assertEqual([kind for kind, _ in received], ["delta", "delta", "done"])
        self.assertEqual(received[0][1], {"text": "The bin lorry comes on Thursday."})
        self.assertEqual(received[1][1], {"text": " " + conversation.MODEL_DOWN})
        self.assertEqual(response.text.count("The bin lorry comes on Thursday."), 1)
        self.assertNotIn("The fallback answered.", response.text)
        self.assert_done(received[-1][1], silent=False, continue_conversation=False, trace_id=TRACE_ID)
        self.assertEqual(self.saved["outcome"], "model_error")


class LabStreamContractTests(SseContract):
    """``POST /admin/api/test``: the lab's stream and JSON answer, and its extra fields."""

    async def test_the_lab_stream_keeps_the_same_contract(self):
        app = self.build()
        self.provider(app)
        app.dependency_overrides[auth.require_admin] = lambda: ADMIN
        with (
            self.offline(),
            patch("biflok.identity.console_account", AsyncMock(return_value=ADULT)),
            patch("biflok.conversation.stream_answer", answering("A blackbird, I think.")),
            patch("biflok.conversation.answer", AsyncMock(return_value="A blackbird, I think.")),
        ):
            streamed = await self.post(app, "/admin/api/test", {"text": "Say something kind."},
                                       {"Accept": "text/event-stream"})
            plain = await self.post(app, "/admin/api/test", {"text": "Say something kind."})
        received = self.stream(streamed)
        self.assertEqual([kind for kind, _ in received], ["delta", "done"])
        self.assertEqual(received[0][1], {"text": "A blackbird, I think."})
        self.assert_done(received[-1][1], silent=False, trace_id=TRACE_ID)
        self.assertEqual(plain.headers["content-type"], "application/json")
        self.assertEqual(set(plain.json()), {"reply", "trace_id"})
        self.assertEqual(plain.json()["reply"]["text"], "A blackbird, I think.")

    async def test_a_whispered_child_turn_keeps_its_volume_in_done(self):
        app = self.build()
        self.provider(app)
        app.dependency_overrides[auth.require_admin] = lambda: ADMIN
        child = Principal("mila", "recognized", "console_lab", kind="child")
        with (
            self.offline(),
            patch("biflok.identity.console_principal", AsyncMock(return_value=child)),
            # The household clock and its quiet hours are covered elsewhere: here they decide
            # only that this turn is whispered, so the frame that carries the volume can be read.
            patch("biflok.conversation.bedtime", return_value=True),
            patch("biflok.conversation.stream_answer", answering("Time to sleep.")),
        ):
            response = await self.post(app, "/admin/api/test", {
                "text": "Can I have a story?",
                "satellite_id": "assist_satellite.kids",
                "speak_as": "mila",
            }, {"Accept": "text/event-stream"})
        received = self.stream(response)
        self.assertEqual(received[-1][0], "done")
        self.assert_done(received[-1][1], silent=False, volume=conversation.WHISPER_VOLUME, trace_id=TRACE_ID)

    async def test_a_media_room_that_is_asked_a_question_keeps_its_followup_window(self):
        app = self.build(conversation_routing=True)
        app.state.live_routing = StaticRouting(Router(Catalog()))
        app.state.router = Router(Catalog())
        self.provider(app)
        app.dependency_overrides[auth.require_admin] = lambda: ADMIN
        with (
            self.offline(),
            patch("biflok.identity.console_account", AsyncMock(return_value=ADULT)),
            patch("biflok.conversation.stream_answer", answering("Shall I put the kettle on?")),
        ):
            response = await self.post(app, "/admin/api/test", {
                "text": "What's the weather like today?",
                "satellite_id": "assist_satellite.kitchen",
                "simulate": {"media": {"kind": "music", "title": "Kitchen radio"}},
            }, {"Accept": "text/event-stream"})
        received = self.stream(response)
        self.assertEqual(received[-1][0], "done")
        done = self.assert_done(received[-1][1], silent=False, continue_conversation=True,
                                followup_window_s=self.preferences.followup_window_media_seconds)
        self.assertEqual(done["followup_window_s"], 5)

    async def test_a_sound_effect_turn_keeps_the_clip_its_done_names(self):
        app = self.build()
        self.provider(app)
        with self.offline():
            response = await self.post(app, "/v1/converse", {
                "text": "What does the fox say?",
                "satellite_id": "assist_satellite.office",
                "accepts_sound_effects": True,
            }, {"Authorization": f"Bearer {KEY}", "Accept": "text/event-stream"})
        received = self.stream(response)
        self.assertEqual([kind for kind, _ in received], ["done"])
        self.assert_done(received[0][1], silent=True, continue_conversation=False,
                         sound_effect="fox", sound_effect_intro="This is a fox.", trace_id=TRACE_ID)

    async def test_a_wake_word_keeps_the_gate_earcon_in_its_done(self):
        app = self.build(preferences=ConversationSettings(gate_earcon=True), conversation_routing=True)
        app.state.live_routing = StaticRouting(Router(Catalog()))
        self.provider(app)
        with self.offline():
            response = await self.post(app, "/v1/converse", {
                "text": "Hey, Mycroft!",
                "satellite_id": "assist_satellite.living_room",
            }, {"Authorization": f"Bearer {KEY}", "Accept": "text/event-stream"})
        received = self.stream(response)
        self.assertEqual([kind for kind, _ in received], ["done"])
        done = self.assert_done(received[0][1], silent=True, continue_conversation=False, trace_id=None)
        self.assertEqual(done["earcon"], conversation.EARCON)


class ConsoleChatContractTests(SseContract):
    """``POST /admin/api/me/chat``: the counter wrapper, and the same frames underneath."""

    async def test_the_console_chat_stream_is_counted_and_otherwise_unchanged(self):
        app = self.build()
        self.provider(app)
        app.dependency_overrides[auth.session_user] = lambda: SIGNED_IN
        counted = []

        async def model(client, settings, messages, record, *, deadline=None):
            counted.append(overview.in_flight(app.state).count)
            yield "Nothing new."
            yield " All quiet."

        with (
            self.offline(),
            patch("biflok.identity.console_account", AsyncMock(return_value=ADULT)),
            patch("biflok.conversation.stream_answer", model),
            patch("biflok.conversation.home_control.reply", AsyncMock(return_value=None)),
        ):
            response = await self.post(app, "/admin/api/me/chat", {"text": "Good evening."},
                                       {"Accept": "text/event-stream"})
        received = self.stream(response)
        self.assertEqual([kind for kind, _ in received], ["delta", "delta", "done"])
        self.assertEqual([data for kind, data in received[:-1]],
                         [{"text": "Nothing new."}, {"text": " All quiet."}])
        self.assert_done(received[-1][1], silent=False, trace_id=TRACE_ID)
        self.assertEqual(counted, [1])                                     # counted while it streamed
        self.assertEqual(overview.in_flight(app.state).count, 0)            # and not afterwards

    async def test_the_console_chat_answer_without_the_sse_header_still_gets_json(self):
        app = self.build()
        self.provider(app)
        app.dependency_overrides[auth.session_user] = lambda: SIGNED_IN
        with (
            self.offline(),
            patch("biflok.identity.console_account", AsyncMock(return_value=ADULT)),
            patch("biflok.conversation.answer", AsyncMock(return_value="Nothing new.")),
            patch("biflok.conversation.home_control.reply", AsyncMock(return_value=None)),
        ):
            response = await self.post(app, "/admin/api/me/chat", {"text": "Good evening."})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/json")
        body = response.json()
        self.assertEqual(body["trace_id"], TRACE_ID)
        self.assertEqual(body["reply"]["text"], "Nothing new.")
        self.assertFalse(body["reply"]["silent"])
        self.assertNotIn("event:", response.text)
        self.assertEqual(overview.in_flight(app.state).count, 0)
