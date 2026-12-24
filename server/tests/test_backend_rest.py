"""A model backend that just failed rests, so the next rounds do not pay its timeout again."""

import unittest

import httpx

from biflok import llm
from biflok.config import Backend, Settings


def settings() -> Settings:
    return Settings(api_key="fixture", primary=Backend(url="http://primary.test/v1", model="p"),
                    fallback=Backend(url="http://fallback.test/v1", model="f"))


class BackendRestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        llm.resting.clear()
        self.addCleanup(llm.resting.clear)
        self.calls: list[str] = []
        self.primary_up = False

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.host)
        if request.url.host == "primary.test" and not self.primary_up:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"choices": [{"message": {"content": request.url.host}}]})

    async def ask(self) -> str:
        records: list[tuple[str, str]] = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.answer)) as client:
            text = await llm.answer(client, settings(), [{"role": "user", "content": "hi"}],
                                    lambda role, started, outcome: records.append((role, outcome)))
        self.records = records
        return text

    async def test_a_refused_primary_is_passed_over_while_it_rests(self):
        self.assertEqual(await self.ask(), "fallback.test")
        self.assertEqual(self.calls, ["primary.test", "fallback.test"])
        self.calls.clear()
        self.assertEqual(await self.ask(), "fallback.test")
        self.assertEqual(self.calls, ["fallback.test"])
        self.assertEqual([role for role, _ in self.records], ["model.fallback"])

    async def test_the_primary_comes_back_once_its_rest_is_over(self):
        await self.ask()
        llm.resting[str(settings().primary.url)] = 0.0
        self.primary_up = True
        self.calls.clear()
        self.assertEqual(await self.ask(), "primary.test")
        self.assertNotIn(str(settings().primary.url), llm.resting)

    def test_a_resting_primary_is_still_tried_last(self):
        llm.resting[str(settings().primary.url)] = float("inf")
        self.assertEqual([role for role, _ in llm.backends(settings())], ["model.fallback", "model.primary"])
        llm.resting[str(settings().fallback.url)] = float("inf")
        self.assertEqual([role for role, _ in llm.backends(settings())], ["model.primary", "model.fallback"])
