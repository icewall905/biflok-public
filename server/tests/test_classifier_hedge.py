"""A slow routing model does not cost the room its whole limit when a second model is there."""

import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

from biflok import llm
from biflok.config import Backend
from biflok.routing import classifier
from biflok.routing.catalog import defaults
from biflok.routing.engine import ClassifierContext

FIRST = Backend(url="http://primary.test/v1", model="p")
SPARE = Backend(url="http://fallback.test/v1", model="f")


class HedgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        llm.resting.clear()
        self.addCleanup(llm.resting.clear)
        patcher = patch.object(classifier, "HEDGE_SECONDS", .05)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.asked: list[tuple[str, str]] = []

    async def ask(self, *, slow=0.0, broken=False, spare=SPARE):
        async def handle(request):
            self.asked.append((request.url.host, json.loads(request.content)["model"]))
            if request.url.host == "primary.test":
                await asyncio.sleep(slow)
                if broken:
                    return httpx.Response(500)
            return httpx.Response(200, json={"from": request.url.host})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return (await classifier.hedged(client, FIRST, {"model": "p"}, spare)).json()["from"]

    async def test_a_quick_answer_asks_nobody_else(self):
        self.assertEqual(await self.ask(), "primary.test")
        self.assertEqual(self.asked, [("primary.test", "p")])

    async def test_a_slow_one_is_overtaken(self):
        self.assertEqual(await self.ask(slow=5), "fallback.test")
        self.assertEqual(self.asked[-1], ("fallback.test", "f"))

    async def test_a_broken_one_is_replaced(self):
        self.assertEqual(await self.ask(broken=True), "fallback.test")

    async def test_a_resting_spare_is_not_asked(self):
        llm.failed(SPARE, llm.ModelError("connect_error", retryable=True))
        self.assertEqual(await self.ask(slow=.1), "primary.test")
        self.assertEqual(len(self.asked), 1)

    async def test_without_a_spare_the_first_is_awaited(self):
        self.assertEqual(await self.ask(slow=.1, spare=None), "primary.test")

    async def test_with_the_first_down_only_the_spare_is_asked_and_gets_more_time(self):
        llm.failed(FIRST, llm.ModelError("connect_error", retryable=True))
        asked = []

        async def handle(request):
            asked.append((request.url.host, request.extensions["timeout"]["read"]))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                "expert": "home", "capabilities": ["lights"], "confidence": .9, "ignore": False,
                "addressed_to_assistant": .9, "reason": "request", "room": None})}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            route = await classifier.build_classifier(client, FIRST, fallback=lambda: SPARE)(
                "turn on the lights", set(), ClassifierContext())
        self.assertEqual(route.capabilities, ["lights"])
        self.assertEqual(asked, [("fallback.test", 4.0)])


class CatalogueTests(unittest.TestCase):
    def test_the_prompt_names_every_capability(self):
        config = defaults(None)
        told = classifier.catalogue(config)
        for name in config.capabilities:
            self.assertIn(name, told)
        self.assertIn("Any new mail", told)
