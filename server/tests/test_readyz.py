"""``/readyz`` names what works, and nothing else about it."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from biflok import overview
from biflok.api import create_app
from biflok.config import Backend


def ask(**states):
    rows = [overview.probe(name.replace("__", "."), name, "core", state, detail="http://secret.example")
            for name, state in states.items()]

    async def exercise():
        with patch.object(overview, "services", AsyncMock(return_value=rows)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app()), base_url="http://test") as api:
                return await api.get("/readyz")
    return asyncio.run(exercise())


@pytest.mark.parametrize("primary, fallback, database, code, status", [
    ("up", "up", "up", 200, "ok"), ("down", "up", "up", 200, "degraded"),
    ("down", "off", "up", 503, "down"), ("up", "up", "down", 503, "down"),
])
def test_states(primary, fallback, database, code, status):
    answer = ask(core__database=database, model__primary=primary, model__fallback=fallback)
    assert (answer.status_code, answer.json()["status"]) == (code, status)
    assert "secret" not in answer.text


@pytest.mark.parametrize("accepts, word", [(True, "up"), (False, "degraded")])
def test_a_model_server_that_takes_any_name_is_well(accepts, word):
    asked = []

    def answer(request):
        asked.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "other", "aliases": ["second"]}]})
        return httpx.Response(200 if accepts else 404, json={})

    async def exercise():
        state = SimpleNamespace(overview_transport=httpx.MockTransport(answer))
        backend = Backend(url="http://model.test/v1", model="current")
        assert (await overview.model_probe(state, backend))[0] == word
        assert (await overview.model_probe(state, backend))[0] == word
        assert asked.count("POST") == 1, "one question settles it"
        assert (await overview.model_probe(state, Backend(url="http://model.test/v1", model="second")))[0] == "up"
    asyncio.run(exercise())
