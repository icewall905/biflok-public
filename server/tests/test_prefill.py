"""The classifier never waits behind other model work for long."""

import asyncio
from types import SimpleNamespace
import json
import unittest
from unittest.mock import patch

import httpx

from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.llm import THINKING_ALLOWANCE
from biflok.conversation_settings import ConversationSettings
from biflok.routing.catalog import Catalog
from biflok.routing.engine import RouteResult, Router
from biflok.routing.live import StaticRouting


VERDICT = ('{"expert":"chat","capabilities":[],"confidence":0.9,"room":null,"ignore":false,'
           '"addressed_to_assistant":0.9,"reason":"request"}')


class ClassifierSlotTests(unittest.IsolatedAsyncioTestCase):
    """Turns 1436, 1545, 2169 and 2170: the classifier never waits behind the read-ahead.

    The endpoint has one slot, so whoever holds it blocks everyone else, and the model is a
    fake that takes as long as each test says.
    """

    async def asyncSetUp(self) -> None:
        from biflok.llm import endpoint_slots

        self.backend = Backend(url="http://slots.test/v1", model="fixture", max_streams=1)
        self.slots = endpoint_slots(self.backend)
        self.delay = 0.0

    async def model(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(self.delay)
        return httpx.Response(200, json={"choices": [{"message": {"content": VERDICT}}]})

    async def classify(self):
        from biflok.routing.classifier import build_classifier
        from biflok.routing.engine import ClassifierContext

        client = httpx.AsyncClient(transport=httpx.MockTransport(self.model))
        self.addAsyncCleanup(client.aclose)
        classify = build_classifier(client, self.backend)
        started = asyncio.get_running_loop().time()
        verdict = await classify("tell me something", set(), ClassifierContext())
        return verdict, asyncio.get_running_loop().time() - started

    async def hold(self, seconds: float) -> None:
        async with self.slots:
            await asyncio.sleep(seconds)

    async def test_the_read_ahead_makes_way_for_the_classifier(self):
        from biflok.routing.classifier import make_way

        prefill = asyncio.create_task(self.hold(1.5))
        await asyncio.sleep(0)
        make_way.set(prefill.cancel)
        self.delay = .2
        verdict, took = await self.classify()
        make_way.set(None)
        self.assertIsNotNone(verdict)
        self.assertLess(took, .6)
        self.assertTrue(prefill.cancelled())

    async def test_a_busy_endpoint_costs_the_short_slot_wait_not_the_whole_deadline(self):
        other = asyncio.create_task(self.hold(3))
        self.addCleanup(other.cancel)
        await asyncio.sleep(0)
        verdict, took = await self.classify()
        self.assertIsNone(verdict)
        self.assertLess(took, .8)

    async def test_the_slot_wait_is_not_taken_from_the_verdicts_own_time(self):
        # .3 s waiting for the slot and 1.7 s of model is past 1.9 s together, and the verdict
        # still arrives because each has its own limit.
        asyncio.create_task(self.hold(.3))
        await asyncio.sleep(0)
        self.delay = 1.7
        verdict, took = await self.classify()
        self.assertIsNotNone(verdict)
        self.assertGreater(took, 1.9)
        self.assertEqual(self.slots.in_use, 0)
