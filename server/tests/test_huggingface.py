"""Exercise hf.search_models against a fake Hugging Face API and the pipeline wiring."""

from types import SimpleNamespace
import unittest

import httpx
from pydantic import ValidationError

from biflok import pipeline
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.tools.huggingface import ModelSearchArguments, hf_model_search
from biflok.tools.policy import Approvals

QWEN = [
    {"id": "Qwen/Qwen4-27B", "createdAt": "2026-01-01T00:00:00.000Z",
     "lastModified": "2026-02-01T00:00:00.000Z", "downloads": 1200, "likes": 42,
     "tags": ["text-generation", "qwen"], "pipeline_tag": "text-generation"},
    {"id": "Qwen/Qwen3-1.8B", "createdAt": "2025-06-01T00:00:00.000Z",
     "lastModified": "2025-07-01T00:00:00.000Z", "downloads": 9000, "likes": 8,
     "tags": ["text-generation"], "pipeline_tag": "text-generation"},
    {"id": "Qwen/Qwen4-7B", "createdAt": "2026-01-15T00:00:00.000Z",
     "lastModified": "2026-03-01T00:00:00.000Z", "downloads": 300, "likes": 5,
     "tags": ["text-generation", "chat"], "pipeline_tag": "text-generation"},
]


def transport(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class ModelSearchTests(unittest.IsolatedAsyncioTestCase):
    async def search(self, handler, **arguments):
        async with transport(handler) as client:
            response = await hf_model_search(client).handler(
                ModelSearchArguments.model_validate({"query": "qwen", **arguments})
            )
        return response.data

    async def test_a_normal_list_is_newest_first(self):
        sent = []

        def handler(request):
            sent.append(request)
            return httpx.Response(200, json=QWEN)

        data = await self.search(handler, limit=3)
        self.assertEqual([found["id"] for found in data["models"]],
                         ["Qwen/Qwen4-7B", "Qwen/Qwen4-27B", "Qwen/Qwen3-1.8B"])
        self.assertEqual(data["source"], "Hugging Face")
        first = data["models"][1]
        self.assertEqual((first["created_at"], first["last_modified"], first["downloads"], first["likes"]),
                         ("2026-01-01T00:00:00.000Z", "2026-02-01T00:00:00.000Z", 1200, 42))
        self.assertEqual((first["tags"], first["pipeline_tag"]), (["text-generation", "qwen"], "text-generation"))
        self.assertEqual((sent[0].method, sent[0].url.host, sent[0].url.path),
                         ("GET", "huggingface.co", "/api/models"))
        self.assertEqual(sent[0].url.params["search"], "qwen")
        self.assertEqual(sent[0].url.params["sort"], "lastModified")
        self.assertEqual(sent[0].url.params["direction"], "-1")
        self.assertEqual(sent[0].url.params["limit"], "3")

    async def test_an_empty_answer_is_a_refusal(self):
        def handler(request):
            return httpx.Response(200, json=[])

        with self.assertRaisesRegex(LookupError, "no models"):
            await self.search(handler)

    async def test_http_errors_are_clear_refusals(self):
        def missing(request):
            return httpx.Response(404, json={"error": "not found"})

        with self.assertRaisesRegex(LookupError, "refused the model search \\(HTTP 404\\)"):
            await self.search(missing)

        def broken(request):
            return httpx.Response(503)

        with self.assertRaisesRegex(LookupError, "could not answer now \\(HTTP 503\\)"):
            await self.search(broken)

        def offline(request):
            raise httpx.ConnectError("no route")

        with self.assertRaisesRegex(LookupError, "could not be reached"):
            await self.search(offline)

    async def test_parameters_are_encoded_and_sorted_by_request(self):
        sent = []

        def handler(request):
            sent.append(request)
            return httpx.Response(200, json=QWEN)

        data = await self.search(handler, query="qwen 2.5 & co / v2", sort="downloads", limit=10)
        self.assertIn("qwen+2.5+%26+co+%2F+v2", str(sent[0].url).replace("%20", "+"))
        self.assertEqual(sent[0].url.params.get_list("search"), ["qwen 2.5 & co / v2"])
        self.assertEqual(sent[0].url.params["sort"], "downloads")
        self.assertEqual(sent[0].url.params["limit"], "10")
        # Only the recency sort reorders locally.
        self.assertEqual([found["id"] for found in data["models"]],
                         ["Qwen/Qwen4-27B", "Qwen/Qwen3-1.8B", "Qwen/Qwen4-7B"])

    async def test_arguments_validate_and_rows_are_bounded(self):
        arguments = ModelSearchArguments.model_validate({"query": "qwen"})
        self.assertEqual((arguments.sort, arguments.limit), ("recent", 5))
        for invalid in ({"query": ""}, {"query": "qwen", "limit": 0}, {"query": "qwen", "limit": 11},
                        {"query": "qwen", "sort": "updated"}, {"query": "qwen", "token": "hf_secret"}):
            with self.assertRaises(ValidationError):
                ModelSearchArguments.model_validate(invalid)

        def handler(request):
            return httpx.Response(200, json=[
                {"id": ""},
                "not a model",
                {"id": "Qwen/" + "x" * 400, "tags": ["t" * 90] * 40, "pipeline_tag": "p" * 200,
                 "downloads": "many", "likes": None, "lastModified": "2026-05-01T00:00:00.000Z"},
                {"id": "Qwen/small", "tags": None, "lastModified": "2026-04-01T00:00:00.000Z"},
            ])

        data = await self.search(handler)
        self.assertEqual([found["id"][:9] for found in data["models"]], ["Qwen/xxxx", "Qwen/smal"])
        stripped = data["models"][0]
        self.assertEqual((len(stripped["id"]), len(stripped["tags"]), len(stripped["tags"][0]),
                          len(stripped["pipeline_tag"])), (200, 20, 48, 80))
        self.assertEqual((stripped["downloads"], stripped["likes"]), (None, None))
        self.assertEqual(data["models"][1]["tags"], [])

    def test_routing_keywords_and_pipeline_registration(self):
        router = Router(Catalog())
        for text in ("Any new Hugging Face models", "Which model was released last week",
                     "Look up the Qwen checkpoint"):
            self.assertIn("research", router.keyword_hits(text), text)

        state = SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="https://fixture.test", model="fixture"),
                              web_search_url="https://search.test"),
            db=None, bridge=BridgeCache(), client=None, router=router, configured_tools=[],
            approvals=Approvals(b"fixture"), secret_box=None,
        )
        turn = Turn(text="Which model did Hugging Face release this week?", user_id="allowed")
        runtime = pipeline.runtime_for(state, turn, request_text=turn.text)
        self.assertIn("hf.search_models", runtime.registry.tools)
        unrelated = pipeline.runtime_for(state, turn, request_text="Add milk to the shopping list.")
        self.assertNotIn("hf.search_models", unrelated.registry.tools)
