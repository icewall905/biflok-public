"""DB-11: the trace a Desktop turn leaves, and what it refuses to keep.

03 §3.5 and 06 §6.5: one `turns` row per turn with `source="desktop"`, carrying the tool names
and their coordinates, the steps that ran and why the turn stopped, and every frame as the stub
`images.stored()` makes of a picture — never a data URL. Typed text is stored only when
`desktop.retain_turn_text` is on; until then a trace says how long it was (`<27 chars>`). The
context notes the client sent are not stored at all, only how many arrived (05 §5.5).

The turn runs against a scripted model and a scripted client — the harness `test_desktop_loop`
uses — with the disposable database behind it, so every row is read back the way the Conversation
lab reads it, and `usage.record_call`'s own rows are read back beside it: a turn's steps and its
`mode="desktop"` usage rows are the same count.
"""

import json
import os
import unittest
from types import SimpleNamespace
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from biflok import db, llm, usage
from biflok.config import Backend, Settings
from biflok.desktop import loop, protocol
from biflok.desktop.settings import DesktopSettings
from biflok.tools.policy import Actor, Context

#: A 2×2 PNG: the frame every step of these turns carries.
FRAME = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAC0lE"
         "QVR4nGNgQAYAAA4AAamRc7EAAAAASUVORK5CYII=")
#: The stub `images.stored()` makes of that frame: its type and its size, never its bytes.
FRAME_STUB = "[image/png, 0 kB]"
#: What the person typed, and what the bee typed into the window: both must stay out by default.
ASKED = "look in my tax return folder"
TYPED = "my-secret-notes-42"
#: What the client's context carried: a summary and a note, neither of which a trace may keep.
SUMMARY = "They are filing their taxes."
NOTE = "A file manager shows a folder called Tax return 2025"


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


class FakeSession:
    """The session seam `run_turn` uses, answering every action with a fresh frame."""

    def __init__(self, *, settings: DesktopSettings | None = None, answers: int = 8,
                 cancel_after: int | None = None) -> None:
        self.answers = answers
        self.sent: list = []
        self.settings = settings if settings is not None else DesktopSettings()
        self.person_key = "desktop-traces-fixture"
        self.session_id = uuid4()
        self.closed = False
        self.cancel_after = cancel_after
        self.stopped = False
        self.asked: list[protocol.ActionRequest] = []

    async def send(self, message) -> None:
        self.sent.append(message)

    def cancelled(self, turn_id: str) -> bool:
        return self.stopped

    async def request_action(self, *, turn_id: str, action_id: str, tool: str, args: dict,
                             why: str | None = None, needs_confirmation: bool = False,
                             timeout: float = protocol.ACTION_RESULT_TIMEOUT_SECONDS):
        self.asked.append(protocol.ActionRequest(id=action_id, re=turn_id, tool=tool, args=args,
                                                 why=why, needs_confirmation=needs_confirmation))
        if self.cancel_after is not None and len(self.asked) >= self.cancel_after:
            self.stopped = True
        if self.answers <= 0:
            return None
        self.answers -= 1
        return protocol.ActionResult(re=action_id, ok=True, frame=FRAME)

    @property
    def reply(self) -> protocol.TurnReply:
        replies = [message for message in self.sent if isinstance(message, protocol.TurnReply)]
        assert len(replies) == 1, f"a turn answers exactly one reply, not {len(replies)}"
        return replies[0]


def state(client: httpx.AsyncClient, engine: AsyncEngine | None) -> SimpleNamespace:
    """The slice of `app.state` a turn loop reads, over the real database."""
    return SimpleNamespace(
        db=engine, client=client,
        settings=Settings(api_key="fixture",
                          primary=Backend(url="http://model.test/v1", model="fixture")),
    )


def turn_start(turn_id: str, **overrides) -> protocol.TurnStart:
    """One `turn.start` with a frame, a note and a summary the trace must not keep."""
    message = {
        "id": turn_id, "text": ASKED, "allow_actions": True, "frame": FRAME,
        "context": protocol.TurnContext(
            summary=SUMMARY,
            notes=[protocol.NoteEntry(at="2026-12-16T10:00:00Z", text=NOTE, app="dolphin")],
            pinned=["Ship on Friday"],
        ),
        "active_window": protocol.ActiveWindow(app="dolphin", title="Tax return 2025"),
    }
    message.update(overrides)
    return protocol.TurnStart(**message)


def as_json(value):
    """A json or jsonb column, whichever way the driver hands it back."""
    return json.loads(value) if isinstance(value, str) else value


def scripted() -> ScriptedModel:
    """A three-step turn: click at a point, type into the window, then finish."""
    return ScriptedModel(
        streamed(calls=(("desktop.click", {"x": 640, "y": 360, "why": "Open the folder"}),)),
        streamed(calls=(("desktop.type", {"text": TYPED}),)),
        streamed(calls=(("desktop.done", {"summary": "Opened the folder."}),)),
    )


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class DesktopTraceTests(unittest.IsolatedAsyncioTestCase):
    """A scripted turn, its row in `turns`, and the usage rows recorded beside it."""

    async def asyncSetUp(self) -> None:
        usage._calls.clear()
        self.addCleanup(usage._calls.clear)
        self.addCleanup(loop.uninstall)
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.session = FakeSession()
        self.turn_id = str(uuid4())
        self.detail = str(self.session.session_id)
        self.revision = await self.config_revision()
        self.addAsyncCleanup(self.remove_rows)

    async def config_revision(self) -> int:
        """The revision a trace names, made for this test when the database has none."""
        async with self.engine.connect() as connection:
            existing = await connection.scalar(text("SELECT max(id) FROM config_revisions"))
        if existing is not None:
            self.made_revision = False
            return existing
        async with self.engine.begin() as connection:
            self.made_revision = True
            return await connection.scalar(text("""
                INSERT INTO config_revisions (author, assistant_name, system_prompt)
                VALUES ('desktop-traces-fixture', 'Biflok', '') RETURNING id
            """))

    async def remove_rows(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM turns WHERE turn_id = :turn_id"),
                                     {"turn_id": self.turn_id})
            await connection.execute(text("DELETE FROM llm_calls WHERE detail = :detail"),
                                     {"detail": self.detail})
            if self.made_revision:
                await connection.execute(text("DELETE FROM config_revisions WHERE id = :id"),
                                         {"id": self.revision})

    async def drive(self, model: ScriptedModel, session: FakeSession | None = None) -> None:
        """Run one whole turn against the scripted model, over the real database."""
        winner = self.session if session is None else session
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            await loop.run_turn(
                winner, turn_start(self.turn_id), state(client, self.engine),
                scope=loop.Scope(Context(uuid4(), Actor(winner.person_key, "adult")), []),
            )

    async def trace(self, turn_id: str | None = None) -> dict:
        """The row this turn left, exactly as the Conversation lab reads it."""
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT id, turn_id, source, outcome, duration_ms, revision, spans,
                       messages::text AS messages
                FROM turns WHERE turn_id = :turn_id
            """), {"turn_id": turn_id or self.turn_id})).mappings().one()
        found = dict(row)
        found["messages"] = as_json(found["messages"])
        return found

    async def usage_rows(self) -> list[dict]:
        """The `llm_calls` rows this turn's model calls left, once the buffer is flushed."""
        await usage.flush(self.engine)
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT agent_kind, agent, detail, mode, ok, to_jsonb(l)::text AS stored
                FROM llm_calls l WHERE detail = :detail
            """), {"detail": self.detail})
            return [dict(row) for row in rows.mappings()]

    async def test_a_scripted_turn_leaves_a_stubbed_trace(self):
        await self.drive(scripted())
        found = await self.trace()
        stored = found["messages"]

        self.assertEqual(found["source"], "desktop")
        self.assertEqual(found["outcome"], "ok")
        self.assertEqual(found["revision"], self.revision)
        self.assertGreater(found["duration_ms"], 0)
        # The reply, the steps and why the turn stopped are what the lab shows.
        self.assertEqual(stored["output"], "Opened the folder.")
        self.assertEqual(stored["context"]["stopped"], "done")
        self.assertEqual(stored["context"]["steps"], 3)
        self.assertEqual(stored["context"]["bee"], "desktop")
        self.assertEqual(stored["context"]["principal"]["person_key"], self.session.person_key)
        # The tool names and the coordinates the model asked for are there...
        self.assertEqual([line.split(" — ")[0] for line in stored["progress"]],
                         ["desktop.click x=640 y=360", f"desktop.type text=<{len(TYPED)} chars>",
                          "desktop.done"])
        self.assertEqual([line.rsplit(" — ", 1)[1] for line in stored["progress"]],
                         ["ok", "ok", "done"])
        # ...and a span per stage of the turn, so the waterfall has something to draw.
        stages = {span["stage"] for span in found["spans"]}
        self.assertEqual(stages & {"turn", "tool.desktop.click", "tool.desktop.type"},
                         {"turn", "tool.desktop.click", "tool.desktop.type"})
        self.assertEqual([span["outcome"] for span in found["spans"] if span["stage"] == "turn"],
                         ["ok"])

    async def test_the_stored_trace_holds_no_frame_and_no_typed_text(self):
        await self.drive(scripted())
        found = await self.trace()
        stored = found["messages"]
        whole_row = json.dumps(found, default=str)

        # Three frames went into the turn: the question's and one after each action.
        self.assertEqual(stored["frames"], [FRAME_STUB] * 3)
        self.assertEqual(stored["input"], f"<{len(ASKED)} chars>")
        self.assertNotIn("data:image", whole_row)
        self.assertNotIn("base64", whole_row)
        self.assertNotIn(TYPED, whole_row)
        self.assertNotIn(ASKED, whole_row)

    async def test_the_context_notes_are_their_count_and_nothing_they_said(self):
        await self.drive(scripted())
        stored = (await self.trace())["messages"]
        whole_row = json.dumps(stored)

        self.assertEqual((stored["context"]["notes"], stored["context"]["pinned"]), (1, 1))
        self.assertNotIn(NOTE, whole_row)
        self.assertNotIn(SUMMARY, whole_row)
        self.assertNotIn("Tax return 2025", whole_row)   # the window the turn was about
        self.assertNotIn("Ship on Friday", whole_row)    # the pinned note
        # What the client sent is not a place for notes to sit either.
        self.assertEqual(set(stored), {"input", "output", "progress", "silent", "frames", "context"})

    async def test_retain_turn_text_keeps_the_words_and_still_stubs_the_frame(self):
        session = FakeSession(settings=DesktopSettings(retain_turn_text=True))
        model = ScriptedModel(
            streamed(calls=(("desktop.type", {"text": TYPED}),)),
            streamed(text=("Typed it into the window.",)),
        )
        await self.drive(model, session)
        stored = (await self.trace())["messages"]

        self.assertTrue(stored["context"]["retained_text"])
        self.assertEqual(stored["input"], ASKED)
        self.assertEqual(stored["progress"], [f"desktop.type text={TYPED} — ok"])
        self.assertEqual(stored["frames"], [FRAME_STUB, FRAME_STUB])
        self.assertNotIn("data:image", json.dumps(stored))
        # The notes are still only counted, however the text setting is set.
        self.assertEqual(stored["context"]["notes"], 1)
        self.assertNotIn(NOTE, json.dumps(stored))

    async def test_a_cancelled_turn_still_says_why_it_stopped(self):
        session = FakeSession(cancel_after=1)
        model = ScriptedModel(streamed(calls=(("desktop.click", {"x": 10, "y": 20}),)))
        await self.drive(model, session)
        found = await self.trace()
        stored = found["messages"]

        self.assertEqual((found["outcome"], stored["context"]["stopped"]), ("cancelled", "cancelled"))
        self.assertEqual(stored["progress"], ["desktop.click x=10 y=20 — ok"])
        self.assertEqual(stored["input"], f"<{len(ASKED)} chars>")

    async def test_every_model_call_records_desktop_usage_and_the_counts_agree(self):
        await self.drive(scripted())
        stored = (await self.trace())["messages"]
        rows = await self.usage_rows()

        self.assertEqual(len(rows), 3)                       # one row per model call
        self.assertEqual({row["mode"] for row in rows}, {"desktop"})
        self.assertEqual({(row["agent_kind"], row["agent"]) for row in rows}, {("desktop", "Desktop")})
        self.assertEqual({row["detail"] for row in rows}, {self.detail})
        self.assertTrue(all(row["ok"] for row in rows))
        # The trace and the usage rows are two views of the same turn: nothing was dropped.
        self.assertEqual(stored["context"]["steps"], len(rows))
        # A usage row holds counters about a call and nothing that was on screen or typed.
        for row in rows:
            with self.subTest(row=row["agent"]):
                self.assertNotIn("data:image", row["stored"])
                self.assertNotIn(TYPED, row["stored"])
                self.assertNotIn(ASKED, row["stored"])

    async def test_the_performance_report_lists_the_desktop_calls(self):
        await self.drive(scripted())
        await self.usage_rows()                      # flushes the buffer into `llm_calls`
        report = await usage.report(self.engine, days=1)

        desktop = [row for row in report["agents"] if row["agent_kind"] == "desktop"]
        self.assertEqual(len(desktop), 1, report["agents"])
        self.assertEqual(desktop[0]["agent"], "Desktop")
        # One row per agent, however many sessions or earlier runs it has had.
        self.assertGreaterEqual(desktop[0]["calls"], 3)
        self.assertEqual(desktop[0]["runs"], 0)      # a desktop turn has no automation run
        self.assertGreater(desktop[0]["prompt_tokens"], 0)
        self.assertIn("desktop", {row["agent_kind"] for row in report["agents"]})

    async def test_a_turn_with_no_database_writes_no_trace(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            ScriptedModel(streamed(text=("Nothing to record.",)))
        )) as client:
            await loop.run_turn(self.session, turn_start(self.turn_id), state(client, None),
                                scope=loop.Scope(Context(uuid4(), Actor("dana", "adult")), []))
        async with self.engine.connect() as connection:
            found = await connection.scalar(text("SELECT count(*) FROM turns WHERE turn_id = :id"),
                                            {"id": self.turn_id})
        self.assertEqual(found, 0)
        self.assertEqual(self.session.reply.text, "Nothing to record.")


class TraceHelperTests(unittest.TestCase):
    """The pieces that decide what a trace may hold, on their own and without a database."""

    def test_kept_text_is_the_length_unless_the_owner_asked_for_the_words(self):
        self.assertEqual(loop.kept_text(ASKED, retained=False), f"<{len(ASKED)} chars>")
        self.assertEqual(loop.kept_text(ASKED, retained=True), ASKED)
        self.assertEqual(loop.kept_text("", retained=False), "")

    def test_a_frame_becomes_the_stub_images_stored_makes_of_it(self):
        self.assertEqual(loop.frame_stubs([FRAME, FRAME]), [FRAME_STUB, FRAME_STUB])
        self.assertEqual(loop.frame_stubs([]), [])
        self.assertEqual(loop.frame_stubs(["a picture the client made up"]), ["[picture]"])

    def test_an_action_line_keeps_coordinates_and_never_a_tool_s_answer(self):
        call = llm.ToolCall(id="call-1", function=llm.Function(
            name="desktop.click", arguments=json.dumps({"x": 12, "y": 34})),
        )
        result = {"role": "tool", "content": json.dumps(
            {"status": "read", "data": {"ok": True, "note": "a file called payroll.xlsx"}})}

        self.assertEqual(loop.action_lines([call], [result], retained=False),
                         ["desktop.click x=12 y=34 — ok"])
        typed = llm.ToolCall(id="call-2", function=llm.Function(
            name="desktop.type", arguments=json.dumps({"text": TYPED})),
        )
        self.assertEqual(loop.action_lines([typed], [result], retained=False),
                         [f"desktop.type text=<{len(TYPED)} chars> — ok"])
        self.assertEqual(loop.action_lines([typed], [result], retained=True),
                         [f"desktop.type text={TYPED} — ok"])

    def test_a_declined_call_and_a_refused_one_say_so(self):
        call = llm.ToolCall(id="call-1", function=llm.Function(name="desktop.click",
                                                                   arguments="{}"))
        declined = {"content": json.dumps({"status": "read", "data": {"ok": False, "declined": True}})}
        refused = {"content": json.dumps({"status": "denied", "reason": "budget_exhausted"})}
        self.assertEqual(loop.action_lines([call], [declined], retained=False),
                         ["desktop.click — declined"])
        self.assertEqual(loop.action_lines([call], [refused], retained=False),
                         ["desktop.click — denied"])

    def test_the_turn_uuid_is_the_turn_s_own_or_a_fresh_one(self):
        mine = str(uuid4())
        self.assertEqual(str(loop.turn_uuid(mine)), mine)
        self.assertNotEqual(str(loop.turn_uuid("turn-1")), "turn-1")
        self.assertEqual(len(str(loop.turn_uuid(None))), 36)

    def test_the_outcome_is_ok_for_an_answer_and_the_stop_reason_otherwise(self):
        self.assertEqual(loop.trace_outcome(None), "ok")
        self.assertEqual(loop.trace_outcome("done"), "ok")
        for reason in ("step_cap", "budget", "cancelled", "client_timeout", "error"):
            with self.subTest(reason=reason):
                self.assertEqual(loop.trace_outcome(reason), reason)

    def test_a_trace_of_an_unwired_turn_is_still_shaped_like_any_other(self):
        session = FakeSession()
        stop = loop._Stop(loop.NOT_WIRED_TEXT, "error", 0)
        block = loop.trace_messages(turn_start("turn-1"), stop, loop._Marks(), session)

        self.assertEqual(block["input"], f"<{len(ASKED)} chars>")
        self.assertEqual(block["frames"], [])
        self.assertEqual(block["context"]["stopped"], "error")
        self.assertEqual(block["context"]["notes"], 1)
        self.assertNotIn("data:image", json.dumps(block))


if __name__ == "__main__":
    unittest.main()
