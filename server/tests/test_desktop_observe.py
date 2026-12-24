"""DB-09: the observer and the summariser, driven without a socket or a database.

`observe.handle` is the coroutine `sessions.HANDLERS.observe` runs, so every test calls it with
the two things a real session gives it — itself and the client's message — plus the
application state its model endpoint and prompt overrides come from. The session is a stand-in
that records what was sent, the model is an `httpx.MockTransport`, and the clock is the test's
own, so the minute's window can be walked without waiting for it.

What the module must never do is as much under test as what it sends: no note from a private
window, no second no-vision error, no frame or note text in a log line, and nothing written
anywhere (there is no database here at all, and none is wanted).
"""

import asyncio
import json
import os
import time
import unittest
import unittest.mock
from uuid import uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient

from biflok import api_tokens, db, model_settings
from biflok.config import Backend, Settings
from biflok.desktop import api as desktop_api
from biflok.desktop import observe, protocol, sessions

#: A 2×2 PNG data URL: the smallest frame the protocol accepts, good enough to be sent on.
FRAME = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAC0lE"
         "QVR4nGNgQAYAAA4AAamRc7EAAAAASUVORK5CYII=")

PRIMARY_URL = "http://primary.test/v1"
FALLBACK_URL = "http://fallback.test/v1"

NOTE = {"text": "Editing a shopping list in Kate", "app": "org.kde.kate", "activity": "writing",
        "importance": 2, "tags": ["notes", "kate"]}


class Vision:
    """A fake model backend: answers what the test queued and keeps every request it got.

    An answer is either the text of the reply or a status code to refuse with, which is how
    the tests tell a backend that has JSON mode from one that does not, and a model that can
    see from one that cannot.
    """

    def __init__(self, *answers, model: str = "vision-fast") -> None:
        self.answers = list(answers)
        self.model = model
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if not self.answers:
                return httpx.Response(500, text="no answer was queued")
            answer = self.answers.pop(0)
            if isinstance(answer, int):
                return httpx.Response(answer, text="refused")
            return httpx.Response(200, json={
                "choices": [{"message": {"content": answer}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 40},
            })

        return httpx.MockTransport(handle)

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(request.content) for request in self.requests]


class State:
    """The parts of `app.state` an observation reads: the models, the client, the prompts."""

    def __init__(self, *, primary: Backend | None = None, fallback: Backend | None = None,
                 roles: dict | None = None, answers: tuple = ()) -> None:
        self.vision = Vision(*answers)
        self.settings = Settings(
            api_key="fixture",
            primary=primary or Backend(url=PRIMARY_URL, model="vision-fast"),
            fallback=fallback,
        )
        self.model_overrides = model_settings.ModelSettings(
            role_endpoints=dict(model_settings.DEFAULT_ROLE_ENDPOINTS if roles is None else roles),
        )
        self.model_role_endpoints = dict(self.model_overrides.role_endpoints)
        self.client = httpx.AsyncClient(transport=self.vision.transport(), trust_env=False)
        # The prompt registry's own defaults: no `prompt_overrides` row is read.
        self.db = None

    async def close(self) -> None:
        await self.client.aclose()


class FakeSession:
    """The parts of a `DesktopSession` the observer touches, and a record of what it sent."""

    def __init__(self) -> None:
        self.sent: list[protocol.ServerMessage] = []
        self.closed = False
        self.observations = 0
        self.session_id = uuid4()

    async def send(self, message: protocol.ServerMessage) -> None:
        self.sent.append(message)

    def frames(self) -> list[dict]:
        """What went out, as the client reads it."""
        return [json.loads(message.model_dump_json()) for message in self.sent]


def observe_message(**overrides) -> protocol.Observe:
    """The `observe` 02-protocol.md shows, with any field overridden."""
    message = {
        "type": "observe",
        "id": "observe-1",
        "frame": FRAME,
        "previous": None,
        "active_window": {"app": "org.kde.kate", "title": "scratch.txt — Kate"},
        "recent_notes": ["opened the Downloads folder"],
        "summary": "The user is editing a text file.",
    }
    message.update(overrides)
    return protocol.Observe.model_validate(message)


def hello(**overrides) -> dict:
    """The `hello` 02-protocol.md shows, with any field overridden."""
    message = {
        "type": "hello",
        "client": "biflok-desktop-bee",
        "version": "0.1.0",
        "protocol": 1,
        "platform": "kde-wayland",
        "screen": {"width": 2560, "height": 1440,
                   "letterbox": {"x": 0, "y": 0, "w": 1280, "h": 720}},
        "capabilities": ["click", "type", "key", "scroll", "drag"],
    }
    message.update(overrides)
    return message


def summarize_message(**overrides) -> protocol.Summarize:
    """The `summarize` 02-protocol.md shows, with any field overridden."""
    message = {
        "type": "summarize",
        "id": "summarize-1",
        "notes": [{"at": "2026-12-16T10:02:00Z", "text": "opened the Downloads folder"},
                  {"at": "2026-12-16T10:03:00Z", "text": "started a shopping list",
                   "app": "org.kde.kate"}],
        "summary": "The user is tidying up before the weekend.",
    }
    message.update(overrides)
    return protocol.Summarize.model_validate(message)


class ObserverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.session = FakeSession()
        self.state = State()
        self.addAsyncCleanup(self.state.close)
        self.now = 1000.0

    async def observe(self, message: protocol.Observe | None = None):
        """Send one observation and hand back what this message was answered with."""
        return await self.answered(
            observe.handle(self.session, message or observe_message(), self.state,
                           clock=lambda: self.now))

    async def summarize(self, message: protocol.Summarize | None = None):
        return await self.answered(
            observe.summarize(self.session, message or summarize_message(), self.state))

    async def answered(self, call):
        """Run one handler and hand back only the frames it sent, not the earlier ones."""
        before = len(self.session.sent)
        await call
        return [json.loads(message.model_dump_json()) for message in self.session.sent[before:]]

    async def note(self, reply: str):
        """One observation whose model answered ``reply``; the frame it produced."""
        self.state.vision.answers = [reply]
        frames = await self.observe()
        self.assertEqual(len(frames), 1, frames)
        return frames[0]

    # -- A note -----------------------------------------------------------------------------

    async def test_a_note_gives_way_to_a_person_talking(self):
        seen = []

        async def complete(*_, **__):
            seen.append(observe.llm.is_background())
            return "{}"

        with unittest.mock.patch.object(observe.llm, "complete", complete):
            await observe._call(self.state, [], json_mode=True)
        self.assertEqual(seen, [True])

    async def test_a_note_comes_back_in_the_protocol_s_shape(self):
        frame = await self.note(json.dumps(NOTE))
        self.assertEqual(frame["type"], "observe.result")
        self.assertEqual(frame["re"], "observe-1")
        self.assertEqual(frame["note"], NOTE)
        self.assertIsNone(frame["skip_reason"])

    async def test_the_call_asks_for_json_on_the_vision_role_with_a_short_budget(self):
        await self.note(json.dumps(NOTE))
        self.assertEqual(len(self.state.vision.bodies), 1)
        body = self.state.vision.bodies[0]
        self.assertEqual(body["model"], "vision-fast")
        self.assertEqual(body["max_tokens"], observe.MAX_OUTPUT_TOKENS)
        self.assertLessEqual(body["max_tokens"], 300)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        # Thinking is off, so the 300 tokens are the note's rather than a reasoning trace's.
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
        self.assertFalse(body["stream"])
        system, user = body["messages"]
        self.assertIn("SKIP", system["content"])
        parts = user["content"]
        self.assertEqual(parts[0]["type"], "text")
        self.assertIn(observe.EVIDENCE_LABEL, parts[0]["text"])
        self.assertIn("org.kde.kate", parts[0]["text"])
        self.assertIn("opened the Downloads folder", parts[0]["text"])
        self.assertEqual(len(parts), 2, "one frame, and the text beside it")
        self.assertEqual(parts[1], {"type": "image_url", "image_url": {"url": FRAME}})

    async def test_a_previous_frame_is_sent_after_the_current_one(self):
        await self.observe(observe_message(previous=FRAME))
        parts = self.state.vision.bodies[0]["messages"][1]["content"]
        self.assertEqual([part["type"] for part in parts], ["text", "image_url", "image_url"])

    async def test_a_note_is_held_to_the_limits_the_client_stores_it_with(self):
        frame = await self.note(json.dumps({
            "text": "x" * 500, "app": "y" * 200, "activity": "soaring", "importance": "high",
            "tags": ["a", "b", "c", "d", "e", "f", "g"],
        }))
        note = frame["note"]
        self.assertEqual(len(note["text"]), observe.MAX_NOTE_CHARS)
        self.assertEqual(len(note["app"]), observe.MAX_APP_CHARS)
        self.assertEqual(note["activity"], "other", "an activity 02 has no word for")
        self.assertEqual(note["importance"], 3)
        self.assertEqual(note["tags"], ["a", "b", "c", "d", "e"])

    async def test_the_window_is_named_when_the_model_names_no_app(self):
        frame = await self.note(json.dumps({"text": "Reading a release note", "activity": "reading",
                                           "importance": 1}))
        self.assertEqual(frame["note"]["app"], "org.kde.kate")
        self.assertEqual(frame["note"]["tags"], [])

    # -- SKIP and what is not a note ---------------------------------------------------------

    async def test_skip_answers_a_null_note_and_says_why(self):
        frame = await self.note("SKIP")
        self.assertIsNone(frame["note"])
        self.assertEqual(frame["skip_reason"], "unchanged")

    async def test_a_fenced_json_answer_is_read(self):
        frame = await self.note("```json\n" + json.dumps(NOTE) + "\n```")
        self.assertEqual(frame["note"], NOTE)

    async def test_json_wrapped_in_prose_is_read(self):
        frame = await self.note("Nothing new, but here it is:\n" + json.dumps(NOTE) + "\nThanks.")
        self.assertEqual(frame["note"], NOTE)

    async def test_prose_falls_back_to_a_note_rather_than_failing(self):
        frame = await self.note("The user is editing a shopping list in Kate.")
        self.assertEqual(frame["note"]["text"], "The user is editing a shopping list in Kate.")
        self.assertEqual(frame["note"]["activity"], "other")
        self.assertEqual(frame["note"]["importance"], 1)

    async def test_a_broken_json_answer_is_skipped_rather_than_stored(self):
        frame = await self.note('{"text": "half an object, then the model stopped')
        self.assertIsNone(frame["note"], "half an object is not a note")
        self.assertEqual(frame["skip_reason"], "unchanged")

    async def test_an_empty_answer_is_a_skip(self):
        frame = await self.note("   ")
        self.assertIsNone(frame["note"])
        self.assertEqual(frame["skip_reason"], "unchanged")

    async def test_a_private_window_is_blocked_before_a_model_is_called(self):
        frames = await self.observe(observe_message(
            active_window={"app": "Private", "title": "Private Browsing"},
        ))
        self.assertEqual(len(frames), 1)
        self.assertIsNone(frames[0]["note"])
        self.assertEqual(frames[0]["skip_reason"], "blocked")
        self.assertEqual(self.state.vision.requests, [])

    # -- The minute's window ----------------------------------------------------------------

    async def test_six_observations_a_minute_and_the_seventh_is_rate_limited(self):
        self.state.vision.answers = [json.dumps(NOTE)] * 10
        for _ in range(observe.RATE_LIMIT):
            frames = await self.observe()
            self.assertEqual(frames[0]["type"], "observe.result")
        refused = await self.observe()
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0]["type"], "error")
        self.assertEqual(refused[0]["code"], protocol.ERROR_RATE_LIMITED)
        self.assertEqual(refused[0]["re"], "observe-1")
        self.assertEqual(refused[0]["retry_after"], observe.RATE_WINDOW_SECONDS)
        # The refused one cost nothing: six model calls for six notes.
        self.assertEqual(len(self.state.vision.requests), observe.RATE_LIMIT)

    async def test_the_window_frees_up_a_minute_later(self):
        self.state.vision.answers = [json.dumps(NOTE)] * 10
        for _ in range(observe.RATE_LIMIT):
            await self.observe()
        self.now += observe.RATE_WINDOW_SECONDS + 0.1
        frames = await self.observe()
        self.assertEqual(frames[0]["type"], "observe.result")
        self.assertEqual(len(self.state.vision.requests), observe.RATE_LIMIT + 1)

    async def test_each_session_has_its_own_window(self):
        self.state.vision.answers = [json.dumps(NOTE)] * 10
        for _ in range(observe.RATE_LIMIT):
            await self.observe()
        self.assertEqual((await self.observe())[0]["code"], protocol.ERROR_RATE_LIMITED)
        other = FakeSession()
        await observe.handle(other, observe_message(), self.state, clock=lambda: self.now)
        self.assertEqual(other.frames()[0]["type"], "observe.result")

    # -- A backend that cannot see ----------------------------------------------------------

    async def test_a_model_without_vision_says_so_once_and_then_nothing(self):
        self.state.vision.answers = [400, 400]
        with self.assertLogs("biflok.desktop", level="WARNING") as logged:
            first = await self.observe()
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["type"], "error")
        self.assertEqual(first[0]["code"], observe.ERROR_NO_VISION)
        self.assertEqual(first[0]["re"], "observe-1")
        self.assertEqual(len(self.state.vision.requests), 2, "JSON mode, then plain")
        # Nothing more, ever: no frame, no error, no model call (03 §3.3).
        self.assertEqual(await self.observe(), [])
        self.assertEqual(await self.observe(), [])
        self.assertEqual(len(self.state.vision.requests), 2)
        # And the log line names the reason, not the frame.
        self.assertNotIn("data:image", "\n".join(logged.output))
        self.assertNotIn("base64", "\n".join(logged.output))

    async def test_json_mode_is_dropped_when_the_backend_refuses_the_parameter(self):
        self.state.vision.answers = [400, json.dumps(NOTE)]
        frame = await self.observe()
        self.assertEqual(frame[0]["note"], NOTE)
        first, second = self.state.vision.bodies
        self.assertIn("response_format", first)
        self.assertNotIn("response_format", second)

    async def test_a_backend_that_is_down_is_unavailable_rather_than_no_vision(self):
        self.state.vision.answers = [503, 503]
        frames = await self.observe()
        self.assertEqual(frames[0]["code"], observe.ERROR_UNAVAILABLE)
        # A 5xx says nothing about images, so the observer keeps trying next time.
        self.state.vision.answers = [json.dumps(NOTE)]
        self.assertEqual((await self.observe())[0]["note"], NOTE)

    async def test_a_deployment_with_no_model_endpoint_says_unavailable(self):
        self.state.settings = None
        frames = await self.observe()
        self.assertEqual(frames[0]["type"], "error")
        self.assertEqual(frames[0]["code"], observe.ERROR_UNAVAILABLE)
        self.assertEqual(self.state.vision.requests, [])

    # -- The role chain (03 §3.3, DB-04) ----------------------------------------------------

    async def test_vision_fast_mapped_to_the_fallback_endpoint_is_where_the_note_is_written(self):
        self.state = State(
            fallback=Backend(url=FALLBACK_URL, model="fast-model"),
            roles={"primary": "primary", "fallback": "fallback", "vision_fast": "fallback"},
            answers=(json.dumps(NOTE),),
        )
        self.addAsyncCleanup(self.state.close)
        await self.observe()
        self.assertEqual(len(self.state.vision.requests), 1)
        self.assertEqual(str(self.state.vision.requests[0].url), f"{FALLBACK_URL}/chat/completions")
        self.assertEqual(self.state.vision.bodies[0]["model"], "fast-model")

    async def test_an_unmapped_vision_fast_falls_through_vision_to_the_primary(self):
        self.state = State(
            fallback=Backend(url=FALLBACK_URL, model="fast-model"),
            roles={"primary": "primary", "fallback": "fallback", "vision": "fallback"},
            answers=(json.dumps(NOTE),),
        )
        self.addAsyncCleanup(self.state.close)
        await self.observe()
        # `vision_fast` is unmapped, `vision` is mapped: the chain settles on the fallback.
        self.assertEqual(str(self.state.vision.requests[0].url), f"{FALLBACK_URL}/chat/completions")

    def test_the_chain_is_model_settings_own(self):
        # Nothing here resolves roles itself: it asks `model_settings` and takes its answer.
        backend, endpoint = observe.vision_backend(State())
        self.assertEqual((str(backend.url), endpoint), (PRIMARY_URL, "primary"))
        state = State(fallback=Backend(url=FALLBACK_URL, model="fast-model"),
                      roles={"primary": "primary", "fallback": "fallback", "vision_fast": "fallback"})
        self.addAsyncCleanup(state.close)
        backend, endpoint = observe.vision_backend(state)
        self.assertEqual((str(backend.url), endpoint), (FALLBACK_URL, "fallback"))

    # -- Summarize (compaction, 05 §5.2) ----------------------------------------------------

    async def test_summarize_folds_the_notes_into_a_summary(self):
        self.state.vision.answers = ["The user tidied Downloads and started a shopping list."]
        frames = await self.summarize()
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["type"], "summarize.result")
        self.assertEqual(frames[0]["re"], "summarize-1")
        self.assertEqual(frames[0]["summary"],
                         "The user tidied Downloads and started a shopping list.")
        body = self.state.vision.bodies[0]
        self.assertNotIn("response_format", body, "a summary is prose, not JSON")
        self.assertEqual(body["max_tokens"], observe.MAX_OUTPUT_TOKENS)
        system, user = body["messages"]
        self.assertIn("summary", system["content"])
        self.assertIn("opened the Downloads folder", user["content"])
        self.assertIn("started a shopping list", user["content"])
        self.assertIn("tidying up before the weekend", user["content"])
        self.assertEqual(user["content"].count("image_url"), 0)
        self.assertNotIn("images", user, "text only: the summariser never sees a frame")

    async def test_a_summary_is_capped_at_what_the_client_stores(self):
        self.state.vision.answers = ["s" * 5000]
        frames = await self.summarize()
        self.assertEqual(len(frames[0]["summary"]), observe.MAX_SUMMARY_CHARS)

    async def test_a_model_that_cannot_summarise_is_unavailable_and_not_no_vision(self):
        self.state.vision.answers = [400]
        frames = await self.summarize()
        self.assertEqual(frames[0]["code"], observe.ERROR_UNAVAILABLE)
        self.assertEqual(len(self.state.vision.requests), 1, "no second attempt without JSON mode")

    async def test_summarize_asks_nothing_of_a_closed_socket(self):
        self.session.closed = True
        self.state.vision.answers = ["A summary nobody will hear."]
        self.assertEqual(await self.summarize(), [])
        self.assertEqual(self.state.vision.requests, [])

    # -- The seams `sessions.py` calls ------------------------------------------------------

    async def test_install_hands_both_handlers_to_every_session(self):
        self.addCleanup(observe.uninstall)
        handlers = observe.install(self.state, clock=lambda: self.now)
        self.assertIs(sessions.HANDLERS.observe, handlers.observe)
        self.assertIs(sessions.HANDLERS.summarize, handlers.summarize)
        self.assertIsNone(handlers.turn, "the turn loop is DB-08's, not this module's")
        # The installed handler is the same coroutine as `handle`, with the state bound.
        self.state.vision.answers = [json.dumps(NOTE)]
        await sessions.HANDLERS.observe(self.session, observe_message())
        self.assertEqual(self.session.frames()[0]["note"], NOTE)
        self.state.vision.answers = ["The user tidied Downloads."]
        await sessions.HANDLERS.summarize(self.session, summarize_message())
        self.assertEqual(self.session.frames()[-1]["summary"], "The user tidied Downloads.")

    async def test_handle_can_be_bound_straight_onto_the_session_handlers(self):
        # The other legal wiring: `install` first, then the coroutines themselves, with no
        # state argument — this is the shape 03's `Observe`-handler seam asks for.
        self.addCleanup(observe.uninstall)
        observe.install(self.state)
        sessions.HANDLERS.observe = observe.handle
        sessions.HANDLERS.summarize = observe.summarize
        self.state.vision.answers = [json.dumps(NOTE), "The user tidied Downloads."]
        await sessions.HANDLERS.observe(self.session, observe_message())
        await sessions.HANDLERS.summarize(self.session, summarize_message())
        frames = self.session.frames()
        self.assertEqual(frames[0]["note"], NOTE)
        self.assertEqual(frames[1]["summary"], "The user tidied Downloads.")

    async def test_uninstall_takes_the_observer_out_again(self):
        self.addCleanup(observe.uninstall)
        observe.install(self.state)
        observe.uninstall()
        self.assertIsNone(sessions.HANDLERS.observe)
        self.assertIsNone(sessions.HANDLERS.summarize)
        # With nothing installed, `handle` left to the installed state has no model to call.
        frames = await self.observe()
        self.assertEqual(frames[0]["code"], observe.ERROR_UNAVAILABLE)

    async def test_a_closed_socket_is_answered_nothing(self):
        self.session.closed = True
        self.state.vision.answers = [json.dumps(NOTE)]
        self.assertEqual(await self.observe(), [])
        self.assertEqual(self.state.vision.requests, [])

    async def test_nothing_the_observer_keeps_reaches_a_database(self):
        # The ticket's "nothing persisted" has one seam: the session's own memory.
        self.state.vision.answers = [json.dumps(NOTE)]
        await self.observe()
        held = self.session.observe_state
        self.assertIsInstance(held, observe.SessionState)
        self.assertEqual(dict(held.__dict__).keys(), {"calls", "vision_refused"})
        self.assertEqual(len(held.calls), 1)
        self.assertFalse(held.vision_refused)
        # And the module holds no database handle at all.
        self.assertIsNone(self.state.db)


class ParseNoteTests(unittest.TestCase):
    """The lenient reading of one reply, without a model or a socket in the way."""

    def setUp(self) -> None:
        self.message = observe_message()

    def test_the_word_skip_means_nothing_changed(self):
        for reply in ("SKIP", "skip", " Skip.", "SKIP — the screen looks the same"):
            with self.subTest(reply=reply):
                self.assertIsNone(observe.parse_note(reply, self.message))

    def test_a_json_string_holding_skip_is_still_a_skip(self):
        self.assertIsNone(observe.parse_note(json.dumps("SKIP"), self.message))

    def test_a_one_item_list_is_read_as_the_object(self):
        note = observe.parse_note(json.dumps([NOTE]), self.message)
        self.assertEqual(note.text, NOTE["text"])

    def test_a_note_with_no_text_is_not_a_note(self):
        self.assertIsNone(observe.parse_note(json.dumps({"app": "org.kde.kate"}), self.message))
        self.assertIsNone(observe.parse_note(json.dumps({"text": "   "}), self.message))

    def test_the_importance_reads_a_number_or_a_word(self):
        for value, expected in ((1, 1), (3, 3), (9, 3), (0, 1), ("2", 2), ("high", 3),
                                ("low", 1), (True, 1), (None, 1), ("nonsense", 1)):
            with self.subTest(value=value):
                note = observe.parse_note(
                    json.dumps({"text": "A note", "importance": value}), self.message,
                )
                self.assertEqual(note.importance, expected)

    def test_tags_are_short_clean_and_at_most_five(self):
        note = observe.parse_note(json.dumps({
            "text": "A note", "tags": "kate, notes, #writing",
        }), self.message)
        self.assertEqual(note.tags, ["kate", "notes", "writing"])

    def test_the_private_sentinel_is_read_from_the_app(self):
        self.assertTrue(observe.is_private(observe_message(
            active_window={"app": " Private ", "title": ""})))
        self.assertFalse(observe.is_private(self.message))
        self.assertFalse(observe.is_private(observe_message(active_window=None)))


class TakeSlotTests(unittest.TestCase):
    """The minute's window on its own, because the boundary is where a limit goes wrong."""

    def test_a_refused_request_does_not_take_a_place(self):
        state = observe.SessionState()
        for _ in range(observe.RATE_LIMIT):
            self.assertIsNone(observe.take_slot(state, 100.0))
        self.assertEqual(observe.take_slot(state, 100.0), observe.RATE_WINDOW_SECONDS)
        self.assertEqual(len(state.calls), observe.RATE_LIMIT)

    def test_a_place_frees_one_window_after_it_was_taken(self):
        state = observe.SessionState()
        self.assertIsNone(observe.take_slot(state, 100.0))
        for _ in range(observe.RATE_LIMIT - 1):
            observe.take_slot(state, 130.0)
        wait = observe.take_slot(state, 130.0)
        self.assertIsNotNone(wait)
        self.assertAlmostEqual(wait, 30.0, delta=0.2)
        self.assertIsNone(observe.take_slot(state, 160.5))


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test",
                     "requires the disposable test database")
class ObserverSocketTests(unittest.TestCase):
    """The observer through the real socket: `install`, `sessions.HANDLERS` and `api.py`.

    This is the wiring the ticket leaves to the lead — one `install(app.state)` line — driven
    the way the client drives it: `hello`, `observe`, `summarize` on one socket, and the row
    that says the session is over. The model is a fake transport, so the note is a known
    string, which is also what makes it possible to prove the row never carries it.
    """

    def setUp(self) -> None:
        suffix = uuid4().hex[:8]
        self.person = f"desktop-observe-{suffix}"
        self.username = f"desktop-observe-{suffix}"
        self.engine = create_async_engine(db.database_url(), poolclass=NullPool,
                                          hide_parameters=True)
        self.app_engine = create_async_engine(db.database_url(), poolclass=NullPool,
                                             hide_parameters=True)
        # LIFO: the socket closes, then the rows go, then the engines stop.
        self.addCleanup(self.run_db, self.dispose_engines())
        self.addCleanup(self.run_db, self.drop_fixtures())
        self.run_db(self.create_fixtures())
        self.vision = Vision(json.dumps(NOTE), "The user tidied up the Downloads folder.")
        self.app = FastAPI()
        self.app.state.db = self.app_engine
        self.app.state.client = httpx.AsyncClient(transport=self.vision.transport(),
                                                  trust_env=False)
        self.app.state.settings = Settings(
            api_key="fixture", primary=Backend(url=PRIMARY_URL, model="vision-fast"))
        self.app.state.model_overrides = model_settings.ModelSettings()
        self.app.include_router(desktop_api.router)
        observe.install(self.app.state)
        self.addCleanup(observe.uninstall)
        self.client = self.enterContext(TestClient(self.app))

    def run_db(self, coroutine):
        """Run one piece of the test's own database work in its own loop."""
        return asyncio.run(coroutine)

    async def create_fixtures(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:person, 'Observer', 'adult')"
            ), {"person": self.person})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:person, 'console_user', :username, 'verified')
            """), {"person": self.person, "username": self.username})
            await connection.execute(text("""
                INSERT INTO local_users (username, role, password_hash)
                VALUES (:username, 'admin', 'not-a-real-hash')
            """), {"username": self.username})
        created = await api_tokens.create(self.engine, name="Desktop observer",
                                          scope="limited", person_key=self.person,
                                          created_by=self.username, can_desktop=True)
        self.token, self.token_id = created["token"], created["id"]

    async def dispose_engines(self) -> None:
        await self.app_engine.dispose()
        await self.engine.dispose()

    async def drop_fixtures(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM desktop_sessions WHERE token_id = :id"), {"id": self.token_id})
            await connection.execute(
                text("DELETE FROM api_token_audit WHERE token_id = :id"), {"id": self.token_id})
            await connection.execute(
                text("DELETE FROM api_tokens WHERE id = :id"), {"id": self.token_id})
            await connection.execute(
                text("DELETE FROM person_identities WHERE person_key = :person"),
                {"person": self.person})
            await connection.execute(
                text("DELETE FROM people WHERE key = :person"), {"person": self.person})
            await connection.execute(
                text("DELETE FROM local_users WHERE username = :username"),
                {"username": self.username})

    def greeted(self):
        """A socket whose `hello` was answered, and its `welcome`."""
        socket = self.enterContext(self.client.websocket_connect(
            "/v1/desktop", headers={"authorization": f"Bearer {self.token}"}))
        socket.send_text(json.dumps(hello()))
        welcome = socket.receive_json()
        self.assertEqual(welcome["type"], "welcome", welcome)
        return socket, welcome

    async def _row(self, session_id: str) -> dict:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT id, turns, actions, observations, declined, end_reason
                FROM desktop_sessions WHERE id = CAST(:id AS uuid)
            """), {"id": session_id})).mappings().one()
            return dict(row)

    def row(self, session_id: str) -> dict:
        return self.run_db(self._row(session_id))

    def closed_row(self, session_id: str, timeout: float = 15.0) -> dict:
        """The session's row once the application has closed it, waiting for that write."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            row = self.row(session_id)
            if row["end_reason"] is not None:
                return row
            time.sleep(0.05)
        self.fail(f"the session {session_id} was not closed within {timeout} s")

    def test_observe_and_summarize_are_answered_on_the_socket(self):
        socket, welcome = self.greeted()
        socket.send_json(observe_message().model_dump())
        frame = socket.receive_json()
        self.assertEqual(frame["type"], "observe.result")
        self.assertEqual(frame["re"], "observe-1")
        self.assertEqual(frame["note"], NOTE)

        socket.send_json(summarize_message().model_dump())
        summary = socket.receive_json()
        self.assertEqual(summary["type"], "summarize.result")
        self.assertEqual(summary["summary"], "The user tidied up the Downloads folder.")

        # The socket is still usable, and the session counted one observation and no turn.
        socket.send_json({"type": "ping"})
        self.assertEqual(socket.receive_json(), {"type": "pong"})
        socket.close(1000)
        row = self.closed_row(welcome["session"])
        self.assertEqual((row["observations"], row["turns"], row["actions"], row["declined"]),
                         (1, 0, 0, 0))
        self.assertEqual(row["end_reason"], sessions.END_NORMAL)
        # 06 §6.5: the row knows a session happened, never what was on the screen.
        self.assertNotIn(NOTE["text"], str(row))
        self.assertNotIn("org.kde.kate", str(row))
