"""Reserved output tokens a completion did not use go back to the run's budget."""

import asyncio
import json

import httpx

from biflok import llm
from biflok.config import Backend


def test_unused_reserved_tokens_are_refunded_from_usage():
    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
            "usage": {"completion_tokens": 40},
        })

    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        backend = Backend(url="http://model.test/v1", model="fixture")
        try:
            with llm.limit_model_output(1000) as budget:
                for _ in range(5):
                    await llm.complete(client, backend, [{"role": "user", "content": "hi"}], 5, max_tokens=384)
                return budget.remaining, budget.exhausted
        finally:
            await client.aclose()

    remaining, exhausted = asyncio.run(scenario())
    # Five calls of 384 would not fit in 1000; with refunds they cost 40 each.
    assert remaining == 1000 - 5 * 40 and not exhausted


def test_no_usage_keeps_the_reservation():
    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]})

    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        try:
            with llm.limit_model_output(1000) as budget:
                await llm.complete(client, Backend(url="http://model.test/v1", model="f", disable_thinking=True),
                                   [{"role": "user", "content": "hi"}], 5, max_tokens=384)
                return budget.remaining
        finally:
            await client.aclose()

    assert asyncio.run(scenario()) == 1000 - 384
