"""'Mark that for follow-up': the turn before, from the same place, is marked."""

import json
import os
from types import SimpleNamespace
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import db, followups
from biflok.tools import followup_mark
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry


class RequestTests(unittest.TestCase):
    def test_a_request_to_mark_the_last_turn_is_recognised(self):
        for spoken, comment in (
            ("Mark that for follow up", None),
            ("Please mark that for follow-up, the light did not turn off.", "the light did not turn off"),
            ("Flag the last one for followup.", None),
            ("Can you mark that for follow up please", None),
            ("mark it as needing follow-up because the timer was wrong", "the timer was wrong"),
        ):
            with self.subTest(spoken=spoken):
                self.assertEqual(followup_mark.requested(spoken), (True, comment))

    def test_anything_else_is_left_to_the_turn(self):
        for spoken in ("Mark the kitchen light", "Turn on the light and mark that for follow up",
                       "What does follow up mean?"):
            with self.subTest(spoken=spoken):
                self.assertEqual(followup_mark.requested(spoken), (False, None))


class Trace:
    def __init__(self):
        self.spans, self.diagnostics = [], []

    def record(self, stage, started, outcome):
        self.spans.append((stage, outcome))

    def diagnostic(self, stage, **detail):
        self.diagnostics.append({"stage": stage, **detail})


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class MarkPreviousTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.turns = []
        self.satellite = f"assist_satellite.fixture_{uuid4().hex[:8]}"

    async def asyncTearDown(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM turns WHERE turn_id = ANY(:turns)"), {"turns": self.turns})

    async def insert(self, prompt, **context):
        turn_id = uuid4()
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
                VALUES (:turn_id, 'stream', 'ok', 12, (SELECT min(id) FROM config_revisions), '[]'::jsonb,
                    CAST(:messages AS json)) RETURNING id
            """), {"turn_id": turn_id, "messages": json.dumps({
                "input": prompt, "output": "Fixture reply", "context": context})})
        self.turns.append(turn_id)
        return ident

    def turn(self, text_, **fields):
        return SimpleNamespace(**{"text": text_, "turn_id": uuid4(), "conversation_id": None, "satellite_id": None,
                                  "device_id": None, "_principal": None, **fields})

    async def test_the_previous_turn_at_the_same_satellite_is_marked(self):
        failed = await self.insert("Turn off the office ceiling light", satellite_id=self.satellite)
        elsewhere = await self.insert("Something in another room", satellite_id=self.satellite + "_other")
        trace = Trace()
        reply = await followup_mark.direct(SimpleNamespace(db=self.engine),
                                           self.turn("Mark that for follow-up, it stayed on",
                                                     satellite_id=self.satellite), trace)
        self.assertEqual(reply, "Marked that for follow-up.")
        mark = await followups.for_trace(self.engine, failed)
        self.assertEqual((mark["comment"], mark["created_by"]), ("it stayed on", f"household:{self.satellite}"))
        self.assertIsNone(await followups.for_trace(self.engine, elsewhere))
        self.assertEqual(trace.diagnostics, [{"stage": "followup.mark", "turn": failed}])

    async def test_nowhere_to_look_marks_nothing(self):
        reply = await followup_mark.direct(SimpleNamespace(db=self.engine),
                                           self.turn("Mark that for follow up"), Trace())
        self.assertEqual(reply, "I couldn't find a recent turn here to mark.")

    async def test_the_tool_marks_the_persons_previous_turn(self):
        person = f"fixture-{uuid4().hex[:8]}"
        failed = await self.insert("How long is left?", principal={"person_key": person})
        turn = self.turn("flag that, the timer answer was wrong", _principal=SimpleNamespace(person_key=person))
        tools = followup_mark.followup_tools(SimpleNamespace(db=self.engine), turn)
        executor = Executor(Registry(tools), MemoryLedger(), Approvals(b"fixture"))
        context = Context(uuid4(), Actor(person, "adult"), allow_writes=True)
        decision = await executor.invoke("followup.mark", {"comment": "timer answer was wrong"}, context, Budget())
        self.assertEqual((decision.status, decision.data["turn"]), ("applied", failed))
        self.assertEqual((await followups.for_trace(self.engine, failed))["comment"], "timer answer was wrong")


if __name__ == "__main__":
    unittest.main()
