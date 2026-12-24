"""What a voice turn may promise, and what it may announce later."""

import asyncio
from contextlib import aclosing
from types import SimpleNamespace
import unittest

from biflok import conversation
from biflok.conversation import Turn, TurnTrace
from biflok.hold import Activity
from biflok.identity import Principal
from biflok.routing.engine import RouteResult


def trace_for(**route) -> TurnTrace:
    trace = TurnTrace()
    trace.route = RouteResult(**route)
    trace.signals = SimpleNamespace(addressed=False)
    return trace


class PromiseTests(unittest.IsolatedAsyncioTestCase):
    def test_a_guessed_turn_promises_nothing(self):
        turn = Turn(text="Under or they're gonna get healed", satellite_id="assist_satellite.office")
        self.assertFalse(conversation.may_promise(turn, trace_for(lane="tier1", expert="chat", reason="fallback")))
        self.assertFalse(conversation.may_promise(
            turn, trace_for(lane="tier1", expert="chat", reason="keyword", classifier="low_confidence")))

    async def test_a_guessed_turn_is_ended_silently_where_it_would_have_promised(self):
        written = []
        activity = Activity(request="x", voice=True)

        async def stalled():
            await asyncio.Event().wait()
            yield "never said"

        async def make_handoff():
            written.append("asked")
            return "I'll get back to you on that."

        async def collect(may_handoff):
            async with aclosing(stalled()) as parts:
                updates = conversation.held_parts(
                    parts, hold_after=0, make_hold=None, activity=activity, deadline_seconds=5,
                    handoff_after=.02, make_handoff=make_handoff, may_handoff=may_handoff,
                )
                return [part async for part in updates]

        self.assertEqual(await collect(lambda: False), [])
        self.assertEqual([entry.get("dropped_reason") for entry in activity.log], ["handoff_refused"])
        promised = await collect(lambda: True)
        self.assertTrue(all(isinstance(part, conversation.HandOff) for part in promised), promised)


class AnnounceTests(unittest.TestCase):
    def test_a_guessed_answer_from_nobody_is_not_announced(self):
        turn = Turn(text="Under or they're gonna get healed", satellite_id="assist_satellite.office")
        turn._principal = Principal(None, "household", "satellite", shared=True)
        self.assertFalse(conversation.may_announce(turn, trace_for(lane="tier1", expert="chat", reason="fallback")))

    def test_an_answer_the_room_asked_for_is_announced(self):
        turn = Turn(text="Under or they're gonna get healed", satellite_id="assist_satellite.office")
        turn._principal = Principal(None, "household", "satellite", shared=True)
        self.assertTrue(conversation.may_announce(turn, trace_for(lane="tier1", expert="chat", reason="keyword")))

    def test_a_recognised_voice_is_answered_even_when_the_router_guessed(self):
        turn = Turn(text="When is the next train", satellite_id="assist_satellite.office")
        turn._principal = Principal("hugo", "recognized", "speaker_id", shared=True)
        self.assertTrue(conversation.may_announce(turn, trace_for(lane="tier1", expert="chat", reason="fallback")))
