"""Texting one person: who the words name, what is sent, and that no model is needed (turn 3234)."""

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from biflok import fast_path, person_message, pipeline
from biflok.person_message import Person, find, parse
from biflok.tools import messaging
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry

HUGO = Person("hugo", "Hugo", "adult", "male", "Dad")
NORA = Person("nora", "Nora", "adult", "female")
ELLIE = Person("ellie", "Ellie", "child", "female")
FINN = Person("finn", "Finn", "child", "male", reachable=False)
HOUSE = [ELLIE, FINN, HUGO, NORA]


class ParseTests(unittest.TestCase):
    def test_dictated_messages(self):
        for spoken, recipient, body in (
            ("Text my wife, did you say beer?", "wife", "did you say beer?"),
            ("text my husband I'm running late", "husband", "I'm running late"),
            ("Text Nora what time are you home?", "Nora", "what time are you home?"),
            ("Please text Ellie dinner and a movie tonight", "Ellie", "dinner and a movie tonight"),
            ("Send a message to Hugo saying knock, knock.", "Hugo", "knock, knock."),
            ("Send my wife a text saying I love you", "wife", "I love you"),
            ("Let my husband know that dinner is ready", "husband", "dinner is ready"),
            ("Tell Nora the parcel came", "Nora", "the parcel came"),
        ):
            with self.subTest(spoken):
                request = parse(spoken)
                self.assertIsNotNone(request)
                self.assertEqual((request.recipient, request.body, request.retracted), (recipient, body, False))

    def test_left_to_the_model(self):
        for spoken in ("Tell Nora a joke", "Text Nora about dinner", "Text Nora at five that I'm leaving",
                       "Text Nora I'm late and turn off the lights", "Send Nora a message",
                       "Turn off the lights", "What did Nora text me?"):
            with self.subTest(spoken):
                self.assertIsNone(parse(spoken))

    def test_a_called_off_message_is_retracted(self):
        self.assertTrue(parse("Text my wife dinner is ready, actually never mind").retracted)


class FindTests(unittest.TestCase):
    def test_names_and_relations(self):
        for word, sender, expected in (
            ("wife", "hugo", NORA), ("my wife", "hugo", NORA), ("husband", "nora", HUGO),
            ("Nora", "hugo", NORA), ("norah", "hugo", NORA), ("ellie", "nora", ELLIE),
            ("mom", "ellie", NORA), ("dad", "ellie", HUGO), ("father", "ellie", HUGO),
            # Nobody, or not for this speaker.
            ("husband", "hugo", None), ("wife", "ellie", None), ("me", "hugo", None), ("rita", "hugo", None),
        ):
            with self.subTest(word=word, sender=sender):
                self.assertEqual(find(word, HOUSE, sender), expected)

    def test_a_second_adult_makes_the_relation_ambiguous(self):
        guest = Person("greta", "Greta", "adult", "female")
        self.assertIsNone(find("wife", [*HOUSE, guest], "hugo"))
        self.assertIsNone(find("mom", [*HOUSE, guest], "ellie"))


class SendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.turn = SimpleNamespace(turn_id=uuid4(), text="", satellite_id="assist_satellite.kitchen",
                                    area_id="kitchen", _principal=SimpleNamespace(person_key="hugo"))
        self.state = SimpleNamespace(db=object(), settings=SimpleNamespace(tools_enabled=True))
        self.create = AsyncMock(return_value=(SimpleNamespace(id=7), True))
        self.status = AsyncMock(return_value="sent")
        self.owner = "hugo"
        tool = messaging.send_tool(self.state, sender="hugo", sender_name=AsyncMock(return_value="Hugo"),
                                   turn=self.turn.turn_id)
        runtime = SimpleNamespace(registry=Registry([tool]), budget=Budget())
        runtime.executor = Executor(runtime.registry, MemoryLedger(), Approvals(b"fixture-key"))
        context = Context(self.turn.turn_id, Actor("hugo", "adult"), allow_writes=True)
        for patcher in (
            patch.object(person_message, "household", AsyncMock(return_value=HOUSE)),
            patch.object(messaging, "JobQueue", lambda engine: SimpleNamespace(create=self.create)),
            patch.object(messaging, "delivery_status", self.status),
            patch.object(messaging, "SEND_POLL_SECONDS", 0),
            patch.object(pipeline, "runtime_for", lambda state, turn: runtime),
            patch.object(pipeline, "turn_context", lambda state, turn: context),
            patch.object(pipeline, "scheduling_owner", lambda state, turn: self.owner),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def say(self, text, mode="active"):
        self.turn.text = text
        self.stages = []
        return await fast_path.person_message_reply(
            self.state, self.turn, mode, lambda stage, started, status: self.stages.append((stage, status)), 0.0)

    async def test_the_reported_turn_is_sent_at_once(self):
        self.assertEqual(await self.say("Text my wife, did you say beer?"), "Sent to Nora.")
        owner, job = self.create.await_args.args
        self.assertEqual((owner, job.kind, job.message), ("nora", "intention", "Hugo: did you say beer?"))
        self.assertEqual(self.stages, [("route.fast.message.send", "applied")])

    async def test_the_same_turn_keeps_one_idempotency_key(self):
        await self.say("Text Nora hello there")
        first = self.create.await_args.args[1].idempotency_key
        await messaging.send_tool(self.state, sender="hugo", sender_name=AsyncMock(return_value="Hugo"),
                                  turn=self.turn.turn_id).handler(
            messaging.SendArguments(person="wife", text="hello there"))
        self.assertEqual(self.create.await_args.args[1].idempotency_key, first)

    async def test_a_repeated_call_reports_the_message_already_queued(self):
        self.create.side_effect = messaging.JobConflict("different due time")
        with patch.object(messaging, "queued_job", AsyncMock(return_value=7)) as queued:
            self.assertEqual(await self.say("Text Nora hello there"), "Sent to Nora.")
        queued.assert_awaited_once()

    async def test_delivery_is_never_overstated(self):
        for status, words in (("pending", "queued"), ("failed", "try again"), ("uncertain", "couldn't confirm"),
                              ("skipped", "didn't go through")):
            with self.subTest(status):
                self.turn.turn_id = uuid4()
                self.status.return_value = status
                tool = messaging.send_tool(self.state, sender="hugo", sender_name=AsyncMock(return_value="Hugo"),
                                           turn=self.turn.turn_id)
                output = await tool.handler(messaging.SendArguments(person="Nora", text="hello"))
                self.assertIn(words, output.data["echo"])

    async def test_nothing_is_sent(self):
        for text, reply in (
            ("Text Finn good night", "Finn has no phone or Matrix account I can write to."),
            ("Text my wife dinner is ready, never mind", "Okay, not sending it."),
            ("Text Zebedee hello there", None), ("Tell me the news please", None),
        ):
            with self.subTest(text):
                self.assertEqual(await self.say(text), reply)
        self.assertIsNone(await self.say("Text Nora hello there", mode="shadow"))
        self.create.assert_not_awaited()

    async def test_an_unknown_voice_is_asked_who_it_is(self):
        self.owner = None
        self.turn._principal = SimpleNamespace(person_key=None)
        self.assertEqual(await self.say("Text my wife, did you say beer?"), pipeline.IDENTITY_REPLY)
        self.create.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
