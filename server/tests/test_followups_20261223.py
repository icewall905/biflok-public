"""Turns marked for follow-up on 22 December 2026: timer clock times and made-up list changes."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo

import httpx

from biflok import pipeline
from biflok.settings_store import HomeAssistantSettings
from biflok.tools.lists import ItemArguments, list_tools, recent_addition
from biflok.tools.registry import Registry
from biflok.tools.scheduling import TimerListArguments, TimerStartArguments, timer_tools


class Queue:
    async def create(self, owner, job):
        self.job = SimpleNamespace(id=1, message=job.message, due_at=job.due_at, status="queued", origin_area=None)
        return self.job, True

    async def pending_timers(self, owner, **_):
        return [self.job]


class TimerClockTests(unittest.IsolatedAsyncioTestCase):
    async def test_turn_2430_a_timer_gives_its_time_on_the_household_clock(self):
        zone = ZoneInfo("Europe/Copenhagen")
        tools = Registry(timer_tools(Queue(), owner="fixture", zone=zone)).tools
        before = datetime.now(timezone.utc)
        started = await tools["timers.start"].handler(TimerStartArguments(label="Rice pudding", duration_seconds=10800))
        listed = await tools["timers.list"].handler(TimerListArguments())
        for due in (started.data["due_at"], listed.data["timers"][0]["due_at"]):
            moment = datetime.fromisoformat(due)
            self.assertEqual(moment.utcoffset(), before.astimezone(zone).utcoffset())
            self.assertLess(abs(moment - before - timedelta(hours=3)), timedelta(seconds=5))


def messages(text):
    return [{"role": "user", "content": f"{text}\n\n<turn_context>\n</turn_context>"}]


class ListClaimTests(unittest.TestCase):
    def budget(self, writes=0):
        return SimpleNamespace(writes=writes, reads={}, refusals={}, nudged=False)

    def test_turn_2319_an_addition_no_tool_made_is_not_said(self):
        asked = messages("Also add pecan nuts, please.")
        runtime = SimpleNamespace(budget=self.budget(), registry=SimpleNamespace(
            tools={"lists.add": SimpleNamespace(access="write")}))
        for said in ("Added pecan nuts.", "Pecan nuts are on the grocery list.", "I've added pecan nuts."):
            with self.subTest(said=said):
                self.assertTrue(pipeline.unbacked(said, runtime, asked))
                self.assertEqual(pipeline.checked(said, self.budget(), asked), pipeline.NO_CHANGE)
                self.assertEqual(pipeline.checked(said, self.budget(writes=1), asked), said)

    def test_other_replies_keep_their_words(self):
        for asked, said in (("What is on the list?", "Milk is on the shopping list."),
                            ("Tell me about sugar", "Added sugar is the kind put in by hand."),
                            ("Add pecan nuts", "Which list should they go on?")):
            with self.subTest(said=said):
                self.assertEqual(pipeline.checked(said, self.budget(), messages(asked)), said)


class RecentAdditionTests(unittest.IsolatedAsyncioTestCase):
    def tools(self, state):
        def respond(request):
            if request.method == "GET":
                return httpx.Response(200, json={"entity_id": "todo.shopping_list", "state": "1", "attributes": {}})
            return httpx.Response(200, json=[])

        async def connection():
            return HomeAssistantSettings(url="https://ha.example", token="fixture")

        state.list_transport = httpx.MockTransport(respond)
        return Registry(list_tools(state, connection=connection)).tools

    async def test_only_the_shopping_list_is_remembered(self):
        state = SimpleNamespace()
        tools = self.tools(state)
        await tools["lists.add"].handler(ItemArguments(item="yogurt"))
        self.assertEqual(recent_addition(state).item, "yogurt")
        await tools["lists.add"].handler(ItemArguments(item="call the bank", list="todo.private"))
        self.assertIsNone(recent_addition(state))


class ClockSumTests(unittest.TestCase):
    def test_turn_2432_the_sum_is_worked_out_and_not_guessed(self):
        from biflok import arithmetic, speech_format
        self.assertEqual(speech_format.numbers(arithmetic.clock_sum(
            "If it's four twenty now in three hours, will it be eighteen twenty?")), "No, it'll be nineteen twenty.")
        for said, answer in (
            ("If it's four twenty now, in three hours will it be seven twenty?", "Yes, it'll be 7:20."),
            ("If it's 16:20 now, in three hours, will it be 19:20?", "Yes, it'll be 19:20."),
            ("If it is 4:20 pm, in 3 hours will it be 7:20 am?", "No, it'll be 7:20 PM."),
            ("If it's eleven oh five now, in two hours what time will it be?", "It'll be 1:05."),
            ("If it's 23:30, in half an hour will it be midnight?", None),
            ("If it's twenty past four, in an hour will it be five?", None),
            ("If it's 23:30 now, in 45 minutes, what time will it be?", "It'll be 0:15."),
            ("If it's nine o'clock, in 90 minutes what time will it be?", "It'll be 10:30."),
            ("If it's raining in three hours, will it be cold?", None),
            ("Will it be eighteen twenty in three hours?", None),
        ):
            with self.subTest(said=said):
                self.assertEqual(arithmetic.clock_sum(said), answer)


if __name__ == "__main__":
    unittest.main()
