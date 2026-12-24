"""Faults are told once when they last, and once more when they are over."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

from biflok import faults


class WatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 1000.0
        self.state = "up"
        self.sent: list[str] = []
        self.delivers = True

        async def check():
            if self.state == "breaks":
                raise OSError("secret address")
            return self.state, "It refused."

        async def send(key, message):
            if self.delivers:
                self.sent.append(message)
            return self.delivers

        self.watch = faults.Watch({"model": ("the main model", check)}, send, clock=lambda: self.now)

    async def after(self, seconds, state):
        self.now += seconds
        self.state = state
        await self.watch.look()

    async def test_a_short_fault_is_not_news(self):
        await self.after(0, "down")
        await self.after(60, "up")
        self.assertEqual(self.sent, [])

    async def test_a_lasting_fault_is_told_once_and_its_end_once(self):
        for seconds in (0, 60, 60, 60, 60):
            await self.after(seconds, "down")
        await self.after(60, "up")
        await self.after(60, "up")
        self.assertEqual(self.sent, ["Biflok: the main model is not working. It refused.",
                                     "Biflok: the main model works again, after 5 min."])

    async def test_a_check_that_breaks_is_a_fault_and_leaks_nothing(self):
        await self.after(0, "breaks")
        await self.after(130, "breaks")
        self.assertEqual(self.sent, ["Biflok: the main model is not working. It gives no answer."])

    async def test_a_message_that_did_not_arrive_is_tried_again(self):
        self.delivers = False
        await self.after(0, "down")
        await self.after(130, "down")
        self.delivers = True
        await self.after(30, "down")
        self.assertEqual(len(self.sent), 1)

    async def test_nobody_is_told_without_a_room(self):
        with patch.dict("os.environ", {"BIFLOK_ALERT_ROOM": ""}):
            self.assertIsNone(faults.start(object(), worker=True))


class DumpTests(unittest.IsolatedAsyncioTestCase):
    async def state(self, value):
        class Connection:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

            async def scalar(self, _):
                return value

        class Engine:
            connect = staticmethod(Connection)

        return (await faults.nightly_dump(Engine()))[0]

    async def test_the_age_of_the_last_dump(self):
        def at(hours):
            return {"at": (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()}

        self.assertEqual(await self.state(None), "off")
        self.assertEqual(await self.state(at(20)), "up")
        self.assertEqual(await self.state(json.dumps(at(40))), "down")


if __name__ == "__main__":
    asyncio.run(unittest.main())
