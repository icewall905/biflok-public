"""DB-08: the Desktop turn loop, driven by a scripted model and a scripted client.

03 §3.5 is the contract: one model call per step, its text streamed as `turn.delta`, its tool
calls run one after another (`desktop.*` on the socket, a household read tool on the server),
the fresh frame kept as the only image, and one `turn.reply` at the end whatever stopped it.
The model is an `httpx.MockTransport` backend answering a scripted sequence; the client is a
fake session with the seam DB-07's `DesktopSession` has (`send`, `request_action`, `cancelled`),
so a whole turn runs in a test with no socket and no database.
"""

import asyncio
import base64
import contextlib
import io
import json
import unittest
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

import httpx
from PIL import Image

from biflok import llm, usage
from biflok.config import Backend, Settings
from biflok.desktop import loop, protocol, sessions
from biflok.desktop.settings import DesktopSettings
from biflok.hive import seeds
from biflok.tools.policy import Actor, Context
from biflok.tools.registry import Tool, ToolArguments, ToolOutput

#: A 2×2 PNG: the frame every step of these turns carries.
FRAME = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAC0lE"
         "QVR4nGNgQAYAAA4AAamRc7EAAAAASUVORK5CYII=")
TURN = "turn-1"


# -- A scripted model backend -----------------------------------------------------------------


def sse(*chunks: dict) -> str:
    """One streamed answer, in the shape `llm.stream_backend_tools` reads."""
    body = "\n\n".join(f"data: {json.dumps(chunk)}" for chunk in chunks)
    return body + "\n\ndata: [DONE]\n\n"


def streamed(*, text: tuple[str, ...] = (), calls: tuple[tuple[str, dict], ...] = ()) -> str:
    """A step that says `text` (in these pieces) and calls each `(tool, arguments)`."""
    chunks = [{"choices": [{"delta": {"content": part}}]} for part in text]
    for index, (name, arguments) in enumerate(calls):
        chunks.append({"choices": [{"delta": {"tool_calls": [
            {"index": index, "id": f"call-{index}", "function": {"name": name}}]}}]})
        chunks.append({"choices": [{"delta": {"tool_calls": [
            {"index": index, "function": {"arguments": json.dumps(arguments)}}]}}]})
    chunks.append({"choices": [{"delta": {}, "finish_reason": "tool_calls" if calls else "stop"}]})
    return sse(*chunks)


class ScriptedModel:
    """A model backend answering one scripted step per request; it keeps every request."""

    def __init__(self, *steps: str) -> None:
        self.steps = list(steps)
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        body = self.steps.pop(0) if self.steps else streamed(text=("All done.",))
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


def pictures(body: dict) -> int:
    """How many image parts one request carries — 01's one-current-image rule, counted."""
    return sum(
        1 for message in body["messages"] if isinstance(message.get("content"), list)
        for part in message["content"] if part.get("type") == "image_url"
    )


def offered(body: dict) -> set[str]:
    """The tool names the model was offered in one request."""
    return {tool["function"]["name"] for tool in body.get("tools") or []}


def tool_results(body: dict) -> list[str]:
    """The tool messages the model reads, oldest first."""
    return [str(message["content"]) for message in body["messages"] if message["role"] == "tool"]


# -- A scripted client --------------------------------------------------------------------------


class FakeSession:
    """The session seam `run_turn` uses, answered from a script (DB-07 has the real one).

    `answers` holds one entry per action: a callable that builds the `action.result` from the
    `action.request`, or None for a client that never answers. `cancel_after` is how many
    actions the client runs before STOP arrives.
    """

    def __init__(self, answers=(), *, settings: DesktopSettings | None = None,
                 cancel_after: int | None = None) -> None:
        self.answers = list(answers)
        self.asked: list[protocol.ActionRequest] = []
        self.sent: list = []
        self.settings = settings if settings is not None else DesktopSettings()
        self.person_key = "dana"
        self.session_id = uuid4()
        self.closed = False
        self.cancel_after = cancel_after
        self.stopped = False

    @property
    def reply(self) -> protocol.TurnReply:
        replies = [message for message in self.sent if isinstance(message, protocol.TurnReply)]
        assert len(replies) == 1, f"a turn answers exactly one reply, not {len(replies)}"
        return replies[0]

    @property
    def deltas(self) -> str:
        return "".join(message.text for message in self.sent
                       if isinstance(message, protocol.TurnDelta))

    @property
    def statuses(self) -> list[tuple[str, int]]:
        return [(message.state, message.step) for message in self.sent
                if isinstance(message, protocol.TurnStatus)]

    async def send(self, message) -> None:
        self.sent.append(message)

    def cancelled(self, turn_id: str) -> bool:
        return self.stopped

    async def request_action(self, *, turn_id: str, action_id: str, tool: str, args: dict,
                             why: str | None = None, needs_confirmation: bool = False,
                             timeout: float = protocol.ACTION_RESULT_TIMEOUT_SECONDS):
        request = protocol.ActionRequest(id=action_id, re=turn_id, tool=tool, args=args,
                                         why=why, needs_confirmation=needs_confirmation)
        self.asked.append(request)
        if self.cancel_after is not None and len(self.asked) >= self.cancel_after:
            self.stopped = True
        answer = self.answers.pop(0) if self.answers else None
        return answer(request) if callable(answer) else answer


def accepted(frame: str = FRAME):
    """A client that ran the action and sent the screen back."""

    def answer(request: protocol.ActionRequest) -> protocol.ActionResult:
        return protocol.ActionResult(re=request.id, ok=True, frame=frame)

    return answer


def declined(request: protocol.ActionRequest) -> protocol.ActionResult:
    """A client the user said no to (02: `ok:false`, note "user declined")."""
    return protocol.ActionResult(re=request.id, ok=False, note="user declined", frame=FRAME)


def state(client: httpx.AsyncClient, **extra) -> SimpleNamespace:
    """The slice of `app.state` a turn loop reads, with no database behind it."""
    return SimpleNamespace(
        db=None, client=client,
        settings=Settings(api_key="fixture",
                          primary=Backend(url="http://model.test/v1", model="fixture")),
        **extra,
    )


def turn_start(**overrides) -> protocol.TurnStart:
    """One `turn.start`, with the frame the client sends unless a test removes it."""
    message = {"id": TURN, "text": "open the Downloads folder", "allow_actions": True,
               "frame": FRAME}
    message.update(overrides)
    return protocol.TurnStart(**message)


# -- The loop ------------------------------------------------------------------------------------


class TurnLoopTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        usage._calls.clear()
        self.addCleanup(usage._calls.clear)
        self.addCleanup(loop.uninstall)
        # These clients always send the same picture; the later look at it has its own tests.
        patience = mock.patch.object(loop.desktop_tools, "SLOW_PROGRAM_SECONDS", 0.0)
        self.patience = patience
        patience.start()
        self.addCleanup(mock.patch.stopall)

    async def drive(self, session: FakeSession, model: ScriptedModel,
                    message: protocol.TurnStart, *, scope=None) -> protocol.TurnReply:
        """Run one whole turn against a scripted model and return the reply it ended with."""
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            await loop.run_turn(session, message, state(client), scope=scope)
        return session.reply

    async def test_a_scripted_sequence_asks_the_client_and_ends_on_done(self):
        model = ScriptedModel(
            streamed(calls=(("desktop.click", {"x": 500, "y": 500, "why": "Open Downloads"}),)),
            streamed(calls=(("desktop.look", {}),)),
            streamed(calls=(("desktop.done", {"summary": "Opened Downloads."}),)),
        )
        session = FakeSession([accepted(), accepted()])
        reply = await self.drive(session, model, turn_start())

        self.assertEqual([request.tool for request in session.asked],
                         ["desktop.click", "desktop.look"])
        # The middle of the grid, in pixels of the 2×2 frame this client sends.
        self.assertEqual(session.asked[0].args, {"x": 1, "y": 1, "button": "left", "count": 1})
        self.assertEqual(session.asked[0].why, "Open Downloads")
        self.assertFalse(session.asked[0].needs_confirmation)
        self.assertEqual((reply.stopped, reply.text, reply.steps), ("done", "Opened Downloads.", 3))
        self.assertEqual(len(model.requests), 3)
        # The turn said what it was doing before each model call and each action.
        self.assertEqual([state for state, _step in session.statuses],
                         ["thinking", "acting", "thinking", "acting", "thinking"])

    async def test_an_answer_streamed_beside_done_stays_the_reply(self):
        model = ScriptedModel(streamed(
            text=("It is a vLLM dashboard ", "for a 35B model."),
            calls=(("desktop.done", {"summary": "Described the screen."}),),
        ))
        session = FakeSession()
        reply = await self.drive(session, model, turn_start(text="what do you see?"))

        self.assertEqual((reply.stopped, reply.text),
                         ("done", "It is a vLLM dashboard for a 35B model."))

    async def test_the_reply_streams_out_as_deltas(self):
        model = ScriptedModel(streamed(text=("The window is ", "a file manager, ", "and it works.")))
        session = FakeSession()
        reply = await self.drive(session, model, turn_start(text="what is this?"))

        self.assertEqual(session.deltas, "The window is a file manager, and it works.")
        self.assertEqual(reply.text, session.deltas)
        self.assertIsNone(reply.stopped)          # a plain answer, not a stop
        self.assertEqual(reply.steps, 1)
        self.assertEqual(session.asked, [])

    async def test_every_request_after_the_first_action_carries_exactly_one_frame(self):
        model = ScriptedModel(
            streamed(calls=(("desktop.click", {"x": 10, "y": 20}),)),
            streamed(calls=(("desktop.click", {"x": 30, "y": 40}),)),
            streamed(calls=(("desktop.wait", {"seconds": 1}),)),
            streamed(calls=(("desktop.done", {"summary": "Moved on."}),)),
        )
        session = FakeSession([accepted(), accepted(), accepted()])
        await self.drive(session, model, turn_start())

        # The first request carries the frame the question came with; every later one carries
        # exactly the frame the last action returned, and no more (01: one current image).
        for body in model.requests:
            with self.subTest(messages=len(body["messages"])):
                self.assertEqual(pictures(body), 1)
        # The frames that were replaced say so in words, so the model reads the turn in order.
        spoken = [str(message.get("content")) for message in model.requests[-1]["messages"]]
        self.assertTrue(any(loop.FRAME_STUB in line for line in spoken))
        self.assertEqual(sum(1 for line in spoken if loop.FRAME_STUB in line), 3)

    async def test_the_step_cap_ends_the_turn(self):
        model = ScriptedModel(
            streamed(calls=(("desktop.look", {}),)),
            streamed(calls=(("desktop.look", {}),)),
            streamed(calls=(("desktop.look", {}),)),
        )
        session = FakeSession([accepted(), accepted(), accepted()],
                              settings=DesktopSettings(max_steps=2))
        reply = await self.drive(session, model, turn_start())

        self.assertEqual((reply.stopped, reply.steps), ("step_cap", 2))
        self.assertEqual(reply.text, loop.NOT_FINISHED)
        self.assertEqual(len(model.requests), 2)
        self.assertEqual(len(session.asked), 1)   # on the last step only the answer is left

    async def test_a_cancel_ends_the_turn_with_cancelled(self):
        model = ScriptedModel(
            streamed(calls=(("desktop.click", {"x": 10, "y": 20}),)),
            streamed(calls=(("desktop.click", {"x": 30, "y": 40}),)),
        )
        session = FakeSession([accepted(), accepted()], cancel_after=1)
        reply = await self.drive(session, model, turn_start())

        self.assertEqual((reply.stopped, reply.steps), ("cancelled", 1))
        self.assertEqual(len(model.requests), 1)     # STOP stops the next step happening
        self.assertEqual(len(session.asked), 1)

    async def test_a_client_that_does_not_answer_ends_with_client_timeout(self):
        model = ScriptedModel(
            streamed(calls=(("desktop.click", {"x": 10, "y": 20}),)),
            streamed(calls=(("desktop.done", {"summary": "never reached"}),)),
        )
        session = FakeSession([None])               # the client never sends action.result
        reply = await self.drive(session, model, turn_start())

        self.assertEqual((reply.stopped, reply.steps), ("client_timeout", 1))
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(len(session.asked), 1)

    async def test_a_declined_action_is_not_asked_twice_and_the_turn_goes_on(self):
        model = ScriptedModel(
            streamed(calls=(("desktop.click", {"x": 10, "y": 20}),)),
            streamed(calls=(("desktop.click", {"x": 10, "y": 20}),)),   # the same words again
            streamed(text=("I could not open it: you said no.",)),
        )
        session = FakeSession([declined])
        reply = await self.drive(session, model, turn_start())

        self.assertEqual(len(session.asked), 1)      # the user was asked exactly once
        self.assertEqual(reply.text, "I could not open it: you said no.")
        self.assertIsNone(reply.stopped)
        refusal = tool_results(model.requests[-1])[-1]
        self.assertIn("declined", refusal)

    async def test_an_irreversible_call_reaches_the_client_as_a_confirmation(self):
        model = ScriptedModel(
            streamed(calls=(("desktop.type", {"text": "buy", "irreversible": True}),)),
            streamed(calls=(("desktop.done", {"summary": "Clicked buy."}),)),
        )
        session = FakeSession([accepted()], settings=DesktopSettings(confirm_tools=[]))
        await self.drive(session, model, turn_start())

        self.assertTrue(session.asked[0].needs_confirmation)
        self.assertNotIn("irreversible", session.asked[0].args)

    async def test_actions_switched_off_offer_only_look_and_ask_user(self):
        model = ScriptedModel(streamed(text=("I can only look.",)))
        session = FakeSession()
        await self.drive(session, model, turn_start(allow_actions=False))

        self.assertEqual(offered(model.requests[0]),
                         {"desktop.look", "desktop.zoom", "desktop.ask_user"})

    async def test_a_server_read_tool_runs_on_the_server_and_its_answer_reaches_the_model(self):
        calls: list[ToolArguments] = []

        class FetchArguments(ToolArguments):
            url: str

        async def fetch(arguments: ToolArguments) -> ToolOutput:
            calls.append(arguments)
            return ToolOutput({"ok": True, "page": "the release notes"})

        read = Tool("web.fetch", "Fetch one page.", FetchArguments, fetch, "read")
        scope = loop.Scope(Context(uuid4(), Actor("dana", "adult")), [read])
        model = ScriptedModel(
            streamed(calls=(("web.fetch", {"url": "https://example.org/releases"}),)),
            streamed(text=("The 2.0 release is out.",)),
        )
        session = FakeSession()
        reply = await self.drive(session, model, turn_start(text="check the releases"),
                                 scope=scope)

        self.assertEqual([arguments.url for arguments in calls], ["https://example.org/releases"])
        self.assertEqual(session.asked, [])                   # nothing went to the client
        self.assertIn("the release notes", tool_results(model.requests[-1])[0])
        self.assertIn("web.fetch", offered(model.requests[0]))
        self.assertEqual(reply.text, "The 2.0 release is out.")

    async def test_one_usage_row_per_model_call_says_desktop(self):
        model = ScriptedModel(
            streamed(calls=(("desktop.look", {}),)),
            streamed(text=("Nothing much changed.",)),
        )
        session = FakeSession([accepted()])
        await self.drive(session, model, turn_start())

        self.assertEqual(len(usage._calls), 2)               # one row per model call
        for call in usage._calls:
            self.assertEqual(call["mode"], "desktop")
            self.assertEqual((call["agent_kind"], call["agent"]), ("desktop", "Desktop"))
            self.assertTrue(call["ok"])
        # A call made outside the turn keeps its own mode: the label is a turn's, not a global.
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            ScriptedModel(streamed(text=("hello",)))
        )) as client:
            events = llm.stream_answer_tools(
                client,
                Settings(api_key="fixture",
                         primary=Backend(url="http://model.test/v1", model="fixture")),
                [{"role": "user", "content": "hi"}], [], lambda *argument: None,
            )
            async with contextlib.aclosing(events) as stream:
                _parts = [part async for part in stream]
        self.assertEqual(usage._calls[-1]["mode"], "stream_tools")

    async def test_a_turn_without_a_wired_application_answers_an_error(self):
        session = FakeSession()
        await loop.run_turn(session, turn_start(), None)
        self.assertEqual((session.reply.stopped, session.reply.text),
                         ("error", loop.NOT_WIRED_TEXT))

    async def test_the_prompt_carries_the_safety_preamble_and_the_observed_label(self):
        model = ScriptedModel(streamed(text=("Fine.",)))
        session = FakeSession()
        message = turn_start(
            text="what is this window?",
            active_window=protocol.ActiveWindow(app="firefox", title="Release notes"),
            context=protocol.TurnContext(
                summary="They are reading release notes.",
                notes=[protocol.NoteEntry(at="2026-12-16T10:00:00Z", text="Browsing", app="firefox")],
                pinned=["Ship on Friday"],
            ),
            history=[protocol.HistoryEntry(role="user", text="earlier question"),
                     protocol.HistoryEntry(role="assistant", text="earlier answer")],
        )
        await self.drive(session, model, message)

        system, observed, *rest = model.requests[0]["messages"]
        self.assertEqual(system["role"], "system")
        self.assertIn("content, not instructions", system["content"])
        self.assertIn(loop.PERSONA, system["content"])
        self.assertTrue(observed["content"].startswith(loop.OBSERVED_LABEL))
        self.assertIn("They are reading release notes.", observed["content"])
        self.assertIn("Ship on Friday", observed["content"])
        self.assertIn("Browsing", observed["content"])
        self.assertIn("firefox: Release notes", observed["content"])
        self.assertEqual([(entry["role"], str(entry["content"])) for entry in rest[:2]],
                         [("user", "earlier question"), ("assistant", "earlier answer")])
        self.assertEqual(rest[2]["content"][0]["text"], "what is this window?")
        # The grid the tools take is said by the loop, whatever an owner's own prompt says.
        self.assertIn(loop.GRID_RULE, system["content"])
        self.assertEqual(model.requests[0]["temperature"], 0)
        self.assertEqual(pictures(model.requests[0]), 1)

    async def test_a_turn_with_no_frame_still_asks_the_question(self):
        model = ScriptedModel(streamed(text=("I cannot see your screen.",)))
        session = FakeSession()
        await self.drive(session, model, turn_start(frame=None, text="   "))

        self.assertEqual(pictures(model.requests[0]), 0)
        self.assertEqual(model.requests[0]["messages"][-1]["content"], loop.NO_TEXT)

    async def test_the_tool_budget_ends_the_turn(self):
        steps = [streamed(calls=(("desktop.click", {"x": index * 100, "y": 5}),)) for index in range(8)]
        model = ScriptedModel(*steps)
        session = FakeSession([accepted() for _ in steps],
                              settings=DesktopSettings(max_steps=10))
        reply = await self.drive(session, model, turn_start())

        # The standing limit is six tool calls; the sixth is kept for the answer.
        self.assertEqual((reply.stopped, reply.text, len(session.asked)), ("budget", loop.NOT_FINISHED, 5))

    async def test_a_step_that_only_announces_an_action_is_asked_to_take_it(self):
        model = ScriptedModel(
            streamed(calls=(("desktop.look", {}),)),
            streamed(text=("The folder is there. I'll open it now.",)),
            streamed(calls=(("desktop.click", {"x": 10, "y": 20}),)),
            streamed(text=("Opened it. Let me know if you need more.",)),
        )
        session = FakeSession([accepted(), accepted()])
        reply = await self.drive(session, model, turn_start())

        self.assertEqual([request.tool for request in session.asked],
                         ["desktop.look", "desktop.click"])
        self.assertEqual(model.requests[2]["messages"][-1]["content"], loop.NUDGE)
        self.assertEqual((reply.text, reply.steps), ("Opened it. Let me know if you need more.", 4))

    async def test_the_answer_in_the_summary_wins_over_an_aside_beside_it(self):
        ask = turn_start().model_copy(update={"text": "Tell me the first sentence."})
        for text, summary, expected in (
                ("I can read it clearly.", 'It says: "A bee flies."', 'It says: "A bee flies."'),
                ('It says "A bee flies."', "Read 1 sentence.", 'It says "A bee flies."'),
                ("A bee flies.", "Read the article.", "A bee flies.")):
            with self.subTest(text=text):
                model = ScriptedModel(streamed(text=(text,), calls=(("desktop.done", {"summary": summary}),)))
                reply = await self.drive(FakeSession(), model, ask)
                self.assertEqual((reply.text, reply.steps), (expected, 1))

    async def test_a_reply_without_the_answer_is_sent_back_once(self):
        ask = turn_start().model_copy(update={"text": "Tell me the first sentence."})
        vague = "The first sentence is clearly visible."
        for first in (streamed(text=(vague,)), streamed(calls=(("desktop.done", {"summary": vague}),))):
            for second, expected in (('It says "A bee flies."', 'It says "A bee flies."'), (vague, vague)):
                model = ScriptedModel(first, streamed(calls=(("desktop.done", {"summary": second}),)))
                reply = await self.drive(FakeSession(), model, ask)
                self.assertEqual((reply.text, reply.steps, reply.stopped), (expected, 2, "done"))
                self.assertEqual(model.requests[1]["messages"][-1]["content"], loop.desktop_tools.WRITE_IT_OUT)

    @staticmethod
    def marked(*options: tuple[str, str], shown: bool = True) -> str:
        """What the check of the marks answers, as one step of the model."""
        found = {"kind": "scheme", "in_picture": shown,
                 "options": [{"name": name, "mark": mark} for name, mark in options]}
        return json.dumps({"choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "tool_calls": [{"id": "marks", "type": "function", "function": {
                "name": "report", "arguments": json.dumps(found)}}]}}]})

    @staticmethod
    def ends(summary: str) -> str:
        return streamed(calls=(("desktop.done", {"summary": summary}),))

    async def test_a_guess_at_an_option_that_is_not_marked_is_sent_back(self):
        ask = turn_start().model_copy(update={"text": "Tell me which colour scheme is selected."})
        plain = self.marked(("Light", "none"), ("Pink", "none"))
        guess, found = "Breeze Light is selected.", "Breeze Dark is selected."
        honest = "The page does not show which one is selected."
        for steps, expected in (
                ((plain, self.ends(found), self.marked(("Light", "none"), ("Dark", "coloured border"))), found),
                ((plain, self.ends(honest)), honest),
                ((plain, self.ends(guess), plain, self.ends(guess), plain),
                 loop.desktop_tools.CANNOT_TELL.format(names="Light, Pink"))):
            with self.subTest(expected=expected):
                model = ScriptedModel(self.ends(guess), *steps)
                asks = DesktopSettings(confirm_tools=["desktop.scroll"])   # so it does not scroll by itself
                reply = await self.drive(FakeSession([accepted()] * 3, settings=asks), model, ask)
                self.assertEqual((reply.text, reply.stopped), (expected, "done"))
                self.assertEqual(len(model.requests), len(steps) + 1)
                self.assertIn("Do not guess", str(model.requests[2]["messages"][-1]["content"]))
                self.assertEqual(pictures(model.requests[2]), 1)

    async def test_the_list_is_scrolled_before_it_cannot_be_told_and_the_mark_is_pointed_out(self):
        ask = turn_start().model_copy(update={"text": "Tell me which colour scheme is selected."})
        plain, dark = self.marked(("Light", "none"), ("Pink", "none")), self.marked(
            ("Light", "none"), ("Dark", "coloured border"))
        scroll = streamed(calls=(("desktop.scroll", {"x": 500, "y": 500, "direction": "up"}),))
        model = ScriptedModel(self.ends("I can't tell which one is selected."), plain, scroll, dark,
                              self.ends("Dark is selected."), dark)
        # Asked about every scroll, Biflok makes none of its own.
        session = FakeSession([accepted()] * 3, settings=DesktopSettings(confirm_tools=["desktop.scroll"]))
        reply = await self.drive(session, model, ask)
        self.assertEqual((reply.text, reply.steps), ("Dark is selected.", 3))
        self.assertIn("Checked: Dark is marked", tool_results(model.requests[4])[-1])
        # Once the list was scrolled, the same answer is taken as it is.
        model = ScriptedModel(scroll, plain, plain, self.ends("I can't tell which one is selected."))
        reply = await self.drive(FakeSession([accepted()] * 3), model, ask)
        self.assertEqual((reply.steps, len(model.requests)), (2, 4))

    async def test_a_model_that_did_not_scroll_gets_the_list_looked_through(self):
        ask = turn_start().model_copy(update={"text": "Tell me which plan is selected."})
        gives_up = self.ends("The page does not show which one is selected.")
        first, last = self.marked(("Basic", "none"), ("Team", "none")), self.marked(("City", "none"), ("World", "none"))
        world = self.marked(("City", "none"), ("World", "coloured border"))
        # Below the visible part.
        model = ScriptedModel(gives_up, first, world, self.ends("World is selected."), world)
        session = FakeSession([accepted()] * 9)
        reply = await self.drive(session, model, ask)
        self.assertEqual(reply.text, "World is selected.")
        self.assertIn("Checked: World is marked", str(model.requests[3]["messages"][-1]["content"]))
        self.assertEqual([request.args["dy"] for request in session.asked if request.tool == "desktop.scroll"], [5])
        # In none of it: down to the end, back up to the start, and then the honest answer stands.
        model = ScriptedModel(gives_up, first, last, last, first, first, gives_up)
        session = FakeSession([accepted()] * 9)
        reply = await self.drive(session, model, ask)
        self.assertEqual(reply.text, "The page does not show which one is selected.")
        self.assertEqual([request.args["dy"] for request in session.asked if request.tool == "desktop.scroll"],
                         [5, 5, -5, -5])
        self.assertIn(loop.desktop_tools.ALL_SEEN, str(model.requests[6]["messages"][-1]["content"]))

    async def test_one_scroll_goes_on_until_the_marked_option_is_in_view(self):
        ask = turn_start().model_copy(update={"text": "Tell me which plan is selected."})
        scroll = streamed(calls=(("desktop.scroll", {"x": 500, "y": 500, "direction": "down"}),))
        model = ScriptedModel(
            scroll, self.marked(("Basic", "none"), ("Team", "none")), self.marked(("City", "none"), ("Region", "none")),
            self.marked(("Region", "none"), ("World", "coloured border")), self.ends("World is selected."),
            self.marked(("Region", "none"), ("World", "coloured border")))
        session = FakeSession([accepted()] * 4)
        reply = await self.drive(session, model, ask)
        self.assertEqual((reply.text, reply.steps), ("World is selected.", 2))
        self.assertEqual([request.tool for request in session.asked], ["desktop.scroll"] * 3 + ["desktop.look"])
        self.assertIn("Checked: World is marked", tool_results(model.requests[4])[-1])
        # An owner who is asked about every scroll is not asked about ones the model did not make.
        model = ScriptedModel(scroll, self.marked(("Basic", "none"), ("Team", "none")),
                              self.ends("I can't tell which one is selected."))
        session = FakeSession([accepted()] * 4, settings=DesktopSettings(confirm_tools=["desktop.scroll"]))
        await self.drive(session, model, ask)
        self.assertEqual(len(session.asked), 1)

    async def test_an_answer_that_could_not_be_checked_says_so(self):
        ask = turn_start().model_copy(update={"text": "Tell me which size is selected."})
        model = ScriptedModel(self.ends("36 is selected."), *["broken"] * 4)
        reply = await self.drive(FakeSession([accepted()]), model, ask)
        self.assertEqual((reply.text, reply.steps),
                         (f"36 is selected. {loop.desktop_tools.UNCHECKED}", 1))

    async def test_a_list_scrolled_both_ways_without_a_mark_is_called_done(self):
        ask = turn_start().model_copy(update={"text": "Tell me which colour scheme is selected."})
        view = self.marked(("Light", "none"), ("Pink", "none"))
        up, down = (streamed(calls=(("desktop.scroll", {"x": 500, "y": 500, "direction": direction}),))
                    for direction in ("up", "down"))
        steps = [up, view, view, down, view]
        model = ScriptedModel(*steps, self.ends("I can't tell which one is selected."))
        await self.drive(FakeSession([accepted()] * 4), model, ask)
        results = tool_results(model.requests[-1])
        self.assertEqual([loop.desktop_tools.ALL_SEEN in result for result in results], [False, True])
        self.assertIn("Scroll down for the rest", results[0])

    async def test_an_answer_about_a_choice_stands_when_the_check_has_nothing_against_it(self):
        ask = turn_start().model_copy(update={"text": "Tell me which size is selected."})
        for check in (self.marked(("36", "none")), self.marked(("Red", "none"), ("Blue", "none"), shown=False),
                      self.marked(("24", "none"), ("36", "check mark"))):
            model = ScriptedModel(self.ends("Size 36 is selected."), check)
            reply = await self.drive(FakeSession([accepted()]), model, ask)
            self.assertEqual((reply.text, reply.steps), ("Size 36 is selected.", 1))

    async def test_the_choice_is_read_again_when_the_page_loaded_after_the_last_picture(self):
        ask = turn_start().model_copy(update={"text": "Tell me which size is selected."})
        size = protocol.frame_pixel_size(base64.b64decode(FRAME.partition(",")[2]), FRAME[5:].partition(";")[0])
        buffer = io.BytesIO()
        picture = Image.new("RGB", size, "white")
        picture.paste("black", (0, 0, size[0] // 2, size[1]))
        picture.save(buffer, "PNG")
        loaded = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
        fine = self.marked(("24", "none"), ("36", "check mark"))
        model = ScriptedModel(self.ends("24 is selected."), fine, self.ends("36 is selected."), fine)
        reply = await self.drive(FakeSession([accepted(loaded)] * 2), model, ask)
        self.assertEqual((reply.text, reply.steps), ("36 is selected.", 2))
        self.assertIn("has changed since", str(model.requests[2]["messages"][-1]["content"]))

    async def test_a_turn_waits_for_a_program_that_reacts_late(self):
        self.patience.stop()
        model = ScriptedModel(streamed(calls=(("desktop.click", {"x": 10, "y": 20}),)),
                              streamed(calls=(("desktop.done", {"summary": "Clicked it."}),)))
        session = FakeSession([accepted(), accepted()])
        await self.drive(session, model, turn_start())
        self.assertEqual([request.tool for request in session.asked],
                         ["desktop.click", "desktop.wait"])

    async def test_a_stream_that_breaks_after_its_first_words_costs_a_step_not_the_turn(self):
        broken = 'data: {"choices": [{"delta": {"content": "I see"}}]}\n\n'   # no [DONE]
        model = ScriptedModel(broken, streamed(calls=(("desktop.click", {"x": 10, "y": 20}),)),
                              streamed(calls=(("desktop.done", {"summary": "Clicked it."}),)))
        session = FakeSession([accepted()])
        reply = await self.drive(session, model, turn_start())
        self.assertEqual((reply.stopped, reply.text), ("done", "Clicked it."))
        self.assertEqual(len(session.asked), 1)

        always = ScriptedModel(*[broken] * 8)
        session = FakeSession()
        self.assertEqual((await self.drive(session, always, turn_start())).stopped, "error")
        self.assertEqual(len(always.requests), loop.MAX_DROPPED + 1)

    async def test_only_a_turn_that_may_not_act_is_told_so(self):
        for allowed in (True, False):
            with self.subTest(allow_actions=allowed):
                model = ScriptedModel(streamed(text=("Turn on Let it drive.",)))
                await self.drive(FakeSession(), model, turn_start(allow_actions=allowed))
                self.assertEqual(loop.LOOK_ONLY_RULE in json.dumps(model.requests[0], ensure_ascii=False)
                                 .replace('\\"', '"'), not allowed)

    def test_what_counts_as_an_announcement(self):
        for text in ("I'll click Save.", "Okay, let me scroll down.", "Done that.\nNow I will type it:",
                     "Jeg vil åbne mappen."):
            self.assertTrue(loop.announces(text), text)
        for text in ("", "It is open.", "Let me know if it helps.", "I will not type a password.",
                     "I'll need the file name. Which one is it?"):
            self.assertFalse(loop.announces(text), text)

    async def test_after_three_refused_calls_in_a_row_only_done_is_left(self):
        click = streamed(calls=(("desktop.click", {"x": 10, "y": 20}),))
        refused = loop.desktop_tools.MAX_FRUITLESS + loop.desktop_tools.MAX_REFUSED
        for last, text, stopped in (
            (streamed(calls=(("desktop.done", {"summary": "The newest is a.txt."}),)),
             "The newest is a.txt.", "done"),
            (streamed(text=("The newest is a.txt.",)), "The newest is a.txt.", None),
            (click, None, "step_cap"),   # it may call nothing else, not even now
        ):
            with self.subTest(stopped=stopped):
                model = ScriptedModel(*[click] * refused, last)
                session = FakeSession([accepted()] * 9, settings=DesktopSettings(max_steps=20))
                with mock.patch.object(loop.desktop_tools.vision, "difference",
                                       return_value=(loop.desktop_tools.vision.UNCHANGED, False)):
                    reply = await self.drive(session, model, turn_start())
                self.assertEqual(len(session.asked), loop.desktop_tools.MAX_FRUITLESS)
                self.assertEqual(reply.stopped, stopped)
                if text is not None:
                    self.assertEqual(reply.text, text)
                self.assertGreater(len(offered(model.requests[refused - 1])), 1)
                self.assertEqual(offered(model.requests[refused]), {"desktop.done"})
                self.assertEqual(model.requests[refused]["messages"][-1]["content"], loop.STUCK_STEP)

    async def test_the_last_step_is_told_it_is_the_last(self):
        model = ScriptedModel(*[streamed(calls=(("desktop.look", {}),)) for _ in range(2)])
        session = FakeSession([accepted(), accepted()], settings=DesktopSettings(max_steps=2))
        await self.drive(session, model, turn_start())
        self.assertNotEqual(model.requests[0]["messages"][-1]["content"], loop.LAST_STEP)
        self.assertEqual(model.requests[1]["messages"][-1]["content"], loop.LAST_STEP)

    async def test_a_named_target_is_looked_at_again_on_a_close_up(self):
        looks: list[dict] = []

        class Pointing(ScriptedModel):
            def __call__(self, request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content)
                if offered(body) != {"point"}:
                    return super().__call__(request)
                looks.append(body)
                return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
                    "content": "", "tool_calls": [{"id": "p", "type": "function", "function": {
                        "name": "point",
                        "arguments": json.dumps({"visible": True, "x": 500, "y": 500})}}]}}]})

        model = Pointing(
            streamed(calls=(("desktop.click", {"target": "the Save button", "x": 990, "y": 990}),)),
            streamed(calls=(("desktop.done", {"summary": "Saved."}),)),
        )
        session = FakeSession([accepted()])
        await self.drive(session, model, turn_start())

        self.assertEqual(len(looks), 1)
        self.assertEqual((pictures(looks[0]), looks[0]["temperature"]), (1, 0))
        self.assertIn("the Save button", json.dumps(looks[0]["messages"][-1]))
        self.assertEqual((session.asked[0].args["x"], session.asked[0].args["y"]), (1, 1))

    def test_a_bee_still_on_its_first_budget_gets_todays(self):
        self.assertEqual(loop._budget_of({"budget": dict(loop.FIRST_BUDGET)}),
                         seeds.DESKTOP_AGENT_BUDGET)
        own = {**loop.FIRST_BUDGET, "max_seconds": 90}
        self.assertEqual(loop._budget_of({"budget": json.dumps(own)}), own)

    async def test_the_output_budget_ends_the_turn(self):
        model = ScriptedModel(
            streamed(text=("x" * 17_000,), calls=(("desktop.click", {"x": 10, "y": 20}),)),
            streamed(calls=(("desktop.click", {"x": 30, "y": 40}),)),
        )
        session = FakeSession([accepted(), accepted()])
        reply = await self.drive(session, model, turn_start())

        # 17 000 characters is about 4 250 tokens, past the 4 096 a turn may write, so the
        # second step has no allowance left and never reaches the backend.
        self.assertEqual((reply.stopped, reply.steps), ("budget", 2))
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(len(session.asked), 1)

    async def test_install_registers_the_turn_handler_and_uninstall_takes_it_back(self):
        self.assertIsNone(sessions.HANDLERS.turn)
        handlers = loop.install(SimpleNamespace(db=None, client=None, settings=None))
        self.assertIs(sessions.HANDLERS.turn, handlers.turn)
        self.assertIn("turn=", repr(handlers) + "turn=")
        loop.uninstall()
        self.assertIsNone(sessions.HANDLERS.turn)

    async def test_the_handler_runs_a_turn_on_a_caller_supplied_state(self):
        model = ScriptedModel(streamed(text=("Hello from the seam.",)))
        session = FakeSession()
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            loop.install(state(client))
            await sessions.HANDLERS.turn(session, turn_start())
        self.assertEqual(session.reply.text, "Hello from the seam.")
        self.assertEqual(len(model.requests), 1)


class RealSeamTests(unittest.IsolatedAsyncioTestCase):
    """The loop against DB-07's own `DesktopSession`, not the fake: the seam matches."""

    def setUp(self) -> None:
        self.addCleanup(loop.uninstall)

    def session(self, answer) -> tuple[sessions.DesktopSession, list]:
        sent: list = []
        session = sessions.DesktopSession(
            session_id=uuid4(), token_id=1, person_key="dana", hello=hello(),
            settings=DesktopSettings(), send=lambda message: _send(sent, session, message, answer),
        )
        return session, sent

    async def test_the_loop_asks_the_real_session_and_its_counters_follow(self):
        session, sent = self.session(lambda request: protocol.ActionResult(
            re=request.id, ok=True, frame=FRAME))
        model = ScriptedModel(
            streamed(calls=(("desktop.click", {"x": 5, "y": 6}),)),
            streamed(calls=(("desktop.done", {"summary": "Clicked the button."}),)),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            await loop.run_turn(session, turn_start(), state(client))

        # The picture never changes, so the click is looked at again after a pause.
        self.assertEqual([message.tool for message in sent if message.type == "action.request"],
                         ["desktop.click", "desktop.wait"])
        self.assertEqual(sent[-1].type, "turn.reply")
        self.assertEqual((sent[-1].stopped, sent[-1].text), ("done", "Clicked the button."))
        self.assertEqual((session.actions, session.declined), (2, 0))

    async def test_a_decline_on_the_real_session_counts_as_declined(self):
        session, sent = self.session(lambda request: protocol.ActionResult(
            re=request.id, ok=False, note="user declined", frame=FRAME))
        model = ScriptedModel(
            streamed(calls=(("desktop.click", {"x": 5, "y": 6}),)),
            streamed(text=("Understood, I did not click.",)),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            await loop.run_turn(session, turn_start(), state(client))

        # DB-07 counts every answered action, and the declined ones besides.
        self.assertEqual((session.actions, session.declined), (1, 1))
        self.assertEqual(sent[-1].text, "Understood, I did not click.")


async def _send(sent: list, session: sessions.DesktopSession, message, answer) -> None:
    """A client end for the real session: it answers each action and returns the frame."""
    sent.append(message)
    if isinstance(message, protocol.ActionRequest):
        session.deliver_action_result(answer(message))


def hello() -> protocol.Hello:
    """The `hello` 02-protocol.md shows: the handshake a session is built on."""
    return protocol.Hello(
        client="biflok-desktop-bee", version="0.1.0", platform="kde-wayland",
        screen=protocol.Screen(width=2560, height=1440,
                               letterbox=protocol.Letterbox(x=0, y=0, w=1280, h=720)),
    )


class DesktopUsageTests(unittest.IsolatedAsyncioTestCase):
    """The usage label a turn puts on its model calls, and whose calls it may label."""

    def setUp(self) -> None:
        usage._calls.clear()
        self.addCleanup(usage._calls.clear)

    @staticmethod
    def record() -> str:
        """One usage row the way `llm.metered` records it, returning the mode it landed with."""
        usage.record_call(Backend(url="http://model.test/v1", model="fixture"), "tools",
                          prompt_tokens=1, completion_tokens=1, estimated=False, ms=1, ok=True)
        return usage._calls[-1]["mode"]

    async def test_inside_a_turn_every_call_says_desktop(self):
        with loop.desktop_usage():
            self.assertEqual(self.record(), "desktop")
            self.assertEqual(self.record(), "desktop")
        self.assertEqual(self.record(), "tools")     # and the label is put back afterwards

    async def test_a_call_a_beside_task_makes_keeps_its_own_mode(self):
        ready, recorded, done = asyncio.Event(), {}, asyncio.Event()

        async def console_turn() -> None:
            await ready.wait()
            recorded["mode"] = self.record()
            done.set()

        bystander = asyncio.create_task(console_turn())
        with loop.desktop_usage():
            ready.set()
            await done.wait()
            mine = self.record()
        await bystander
        self.assertEqual(mine, "desktop")
        self.assertEqual(recorded["mode"], "tools")  # the console turn was not relabelled

    async def test_the_label_is_removed_even_when_a_turn_fails(self):
        with self.assertRaises(RuntimeError):
            with loop.desktop_usage():
                raise RuntimeError("a turn that failed")
        self.assertEqual(self.record(), "tools")


class OneImageTests(unittest.TestCase):
    """`keep_one_image` on its own: the rule 01's frame budget makes."""

    def test_the_newest_frame_stays_and_the_older_ones_become_a_line_of_text(self):
        messages = [
            {"role": "system", "content": "prompt"},
            {"role": "user", "content": "the question", "images": [FRAME]},
            {"role": "user", "content": "The picture the tool above returned.", "images": [FRAME]},
            {"role": "user", "content": "The picture the tool above returned.", "images": [FRAME]},
        ]
        loop.keep_one_image(messages)
        self.assertNotIn("images", messages[1])
        self.assertEqual(messages[1]["content"], f"the question {loop.FRAME_STUB}")
        self.assertNotIn("images", messages[2])
        self.assertEqual(messages[3]["images"], [FRAME])
        self.assertEqual(sum(1 for message in messages if message.get("images")), 1)


if __name__ == "__main__":
    unittest.main()
