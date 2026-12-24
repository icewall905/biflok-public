"""Photo analysis (HB-18, 04 §4.9): stash, vision call, fallback and context block.

Every test injects a fake model and a fake HealthHub client (or the real client over
``httpx.MockTransport(FakeHealthHub.handler)``); no network, model endpoint or database
is involved (07 §7.7). The fake objects share one event list so the stash-before-vision
order is pinned directly.
"""

from __future__ import annotations

import base64
import json
import unittest
from typing import Any

import httpx

from biflok import images, llm, model_settings
from biflok.config import Backend, Settings
from biflok.health import photos
from biflok.health.client import HealthHubClient, HealthHubError
from fixtures.fake_healthhub import FakeHealthHub

BASE = "https://health.example"
TOKEN = "healthhub-fixture-token"
JPEG = b"\xff\xd8\xff\xe0fixture-jpeg\xff\xd9"
IMAGE = images.data_url(JPEG, "image/jpeg")
IMAGE_B64 = base64.b64encode(JPEG).decode("ascii")
STASH_PATH = "/stash/2026-12-21/photo-1.jpg"


def answer(**data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


MEAL = answer(
    kind="meal", confidence="high",
    items=[{"name": "Salmon", "g_est": 150, "confidence": "high"},
           {"name": "Potatoes", "g_est": 200, "confidence": "medium"}],
    note="Grilled salmon with potatoes",
)
FRIDGE = answer(
    kind="fridge", confidence="medium",
    items=[{"name": "Eggs", "g_est": 300, "confidence": "high"},
           {"name": "Spinach", "g_est": 100, "confidence": "medium"}],
    note="Top shelf and a drawer",
)
OTHER = answer(kind="other", confidence="high", items=[], note="A bathroom scale")
N8N_MEAL = answer(
    kind="meal", confidence="medium",
    description="A white plate holding grilled salmon with crisp skin and roast potatoes.",
    items=[{"name": "Salmon", "portion": "about 150 g", "prep": "grilled", "notes": "crisp skin"}],
    note="Looks like dinner",
)


class FakeClient:
    """A HealthHub client stand-in that records the stash call on the shared event list."""

    def __init__(self, events: list[str], *, payload: Any = None,
                 error: BaseException | None = None) -> None:
        self.events = events
        self.payload = {"photo_path": STASH_PATH} if payload is None else payload
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def stash_photo(self, data_b64: str, mime: str, person: str | None = None,
                          idempotency_key: str | None = None) -> dict[str, Any]:
        self.events.append("stash")
        self.calls.append({"data_b64": data_b64, "mime": mime, "person": person})
        if self.error is not None:
            raise self.error
        return self.payload


class FakeModel:
    """A vision model stand-in: answers per role (text or exception) and records messages."""

    def __init__(self, events: list[str], answers: dict[str, Any]) -> None:
        self.events = events
        self.answers = answers
        self.calls: list[tuple[str, list[dict[str, Any]]]] = []

    async def __call__(self, role: str, messages: list[dict[str, Any]]) -> str:
        self.events.append(f"model:{role}")
        self.calls.append((role, messages))
        reply = self.answers.get(role)
        if isinstance(reply, BaseException):
            raise reply
        if reply is None:
            raise AssertionError(f"no answer queued for role {role!r}")
        return reply

    @property
    def roles(self) -> list[str]:
        return [role for role, _messages in self.calls]


async def run(answers: dict[str, Any], *, client: Any = None, **kwargs: Any):
    events: list[str] = []
    client = client or FakeClient(events)
    model = FakeModel(events, answers)
    result = await photos.analyze_photo(kwargs.pop("image", IMAGE), client=client,
                                        call_model=model, **kwargs)
    return result, client, model, events


class MealAndContextBlock(unittest.IsolatedAsyncioTestCase):
    async def test_valid_meal_answer_produces_the_photo_analysis_block(self):
        result, client, model, events = await run({"vision": MEAL}, caption="Lunch")
        assert result.stashed is True and result.photo_path == STASH_PATH
        assert result.analysis is not None and result.analysis.kind == "meal"
        lines = result.block.splitlines()
        assert lines[0] == "PHOTO ANALYSIS (kind=meal, confidence=high)"
        assert lines[1] == "What the camera shows: Grilled salmon with potatoes"
        assert "- Salmon (~150 g, confidence high)" in result.block
        assert "- Potatoes (~200 g, confidence medium)" in result.block
        assert "resolve" in result.block and 'source="photo"' in result.block
        assert "TODAY" in result.block and "invite a correction" in result.block
        assert "User's caption: Lunch" in result.block
        assert "THE CAPTION OUTRANKS THIS ANALYSIS" in result.block
        assert "Vision note:" not in result.block  # note is the camera description here
        assert model.roles == ["vision"]
        role, messages = model.calls[0]
        assert role == "vision" and len(messages) == 1
        assert messages[0]["role"] == "user"
        assert "nutrition VISION reporter" in messages[0]["content"]  # DEFAULT_PHOTO_PROMPT
        assert messages[0]["content"].endswith("The user said: Lunch")
        assert messages[0][images.KEY] == [IMAGE]
        wired = images.wire(messages)[0]["content"]
        assert wired == [{"type": "text", "text": messages[0]["content"]},
                         {"type": "image_url", "image_url": {"url": IMAGE}}]

    async def test_prompt_argument_overrides_the_default_seam(self):
        assert photos.PROMPT_KEY == "health.photo"
        result, _client, model, _events = await run({"vision": MEAL}, prompt="CUSTOM PHOTO PROMPT")
        assert result.kind == "meal"
        assert model.calls[0][1][0]["content"] == "CUSTOM PHOTO PROMPT"
        assert "VISION reporter" not in model.calls[0][1][0]["content"]

    async def test_think_block_fence_and_n8n_shape_are_accepted(self):
        raw = " thinkingplanning the description...</think>\n```json\n" + N8N_MEAL + "\n```"
        result, _client, _model, _events = await run({"vision": raw})
        assert result.analysis is not None
        assert result.analysis.kind == "meal" and result.analysis.confidence == "medium"
        item = result.analysis.items[0]
        assert (item.name, item.g_est, item.prep) == ("Salmon", 150.0, "grilled")
        assert "What the camera shows: A white plate" in result.block
        assert "planning" not in result.block
        assert "[grilled]" in result.block and "Vision note: Looks like dinner" in result.block

    async def test_prose_with_nested_item_note_uses_the_outer_root(self):
        raw = (
            "Here is what I see:\n"
            '{"kind":"meal","description":"plate","items":'
            '[{"name":"Salmon","g_est":150,"note":"skin on"}]}'
        )
        result, _client, _model, _events = await run({"vision": raw})
        assert result.analysis is not None
        assert result.analysis.kind == "meal" and result.analysis.description == "plate"
        assert result.analysis.note is None
        item = result.analysis.items[0]
        assert (item.name, item.g_est) == ("Salmon", 150.0)
        assert result.block.startswith("PHOTO ANALYSIS (kind=meal, confidence=unknown)")
        assert "What the camera shows: plate" in result.block
        assert "not food" not in result.block


class StashBeforeVision(unittest.IsolatedAsyncioTestCase):
    async def test_stash_is_called_before_the_vision_run_with_the_picture(self):
        result, client, model, events = await run({"vision": MEAL}, person="@p:test")
        assert events == ["stash", "model:vision"]
        assert client.calls == [{"data_b64": IMAGE_B64, "mime": "image/jpeg",
                                 "person": "@p:test"}]
        assert model.roles == ["vision"] and result.photo_path == STASH_PATH

    async def test_real_client_posts_photos_over_mock_transport(self):
        fake = FakeHealthHub()
        events: list[str] = []
        model = FakeModel(events, {"vision": MEAL})
        async with HealthHubClient(BASE, TOKEN,
                                   transport=httpx.MockTransport(fake.handler)) as client:
            result = await photos.analyze_photo(IMAGE, client=client, call_model=model)
        assert result.photo_path == fake.fixture("stash_photo")["photo_path"]
        assert [(call["method"], call["path"]) for call in fake.calls] == [("POST", "/photos")]
        assert fake.calls[0]["body"] == {"data_b64": IMAGE_B64, "mime": "image/jpeg"}
        assert fake.calls[0]["idempotency_key"]

    async def test_stash_failure_is_swallowed_and_analysis_continues(self):
        client = FakeClient([], error=HealthHubError("unavailable", 0, "Could not reach HealthHub."))
        with self.assertLogs("biflok.health.photos", "WARNING") as logs:
            result, _client, model, events = await run({"vision": MEAL}, client=client)
        assert result.stashed is False and result.photo_path is None
        assert result.analysis is not None and result.analysis.kind == "meal"
        assert model.roles == ["vision"]
        assert "Could not reach HealthHub" not in " ".join(logs.output)

    async def test_bad_picture_is_refused_before_stash_or_model(self):
        events: list[str] = []
        client = FakeClient(events)
        model = FakeModel(events, {"vision": MEAL})
        with self.assertRaises(ValueError):
            await photos.analyze_photo("data:text/html;base64,PGgxPg==", client=client,
                                       call_model=model)
        assert events == [] and client.calls == [] and model.calls == []


class UnreadableAndFallback(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_json_returns_the_unreadable_block_without_raising(self):
        for raw in ("not json at all", "```json\n{\"kind\": \"meal\",\n```", "[1, 2, 3]"):
            with self.subTest(raw=raw):
                result, _client, model, events = await run({"vision": raw})
                assert result.analysis is None
                assert result.block == photos.UNREADABLE_BLOCK
                assert result.block.startswith("PHOTO ANALYSIS")
                assert "photo could not be read" in result.block
                assert model.roles == ["vision"]  # invalid JSON is not a call failure
                assert "primary" not in model.roles
                assert events == ["stash", "model:vision"]
                assert result.photo_path == STASH_PATH

    async def test_wrong_root_shapes_are_unreadable_without_primary_fallback(self):
        for raw in (
            "{}",
            '{"foo": 1}',
            '{"error": "no image"}',
            '{"foo": {"kind": "meal"}}',
            '{"note": "only a note"}',
            'prose before {"name": "Salmon", "note": "skin on"}',
        ):
            with self.subTest(raw=raw):
                result, _client, model, events = await run({"vision": raw})
                assert result.analysis is None
                assert result.block == photos.UNREADABLE_BLOCK
                assert model.roles == ["vision"]  # invalid shape is not a call failure
                assert events == ["stash", "model:vision"]
                assert result.photo_path == STASH_PATH

    async def test_overflowing_gram_value_does_not_raise(self):
        raw = answer(kind="meal", items=[{"name": "Salmon", "g_est": 10 ** 400}])
        result, _client, model, _events = await run({"vision": raw})
        assert model.roles == ["vision"]
        assert result.analysis is not None and result.analysis.kind == "meal"
        item = result.analysis.items[0]
        assert (item.name, item.g_est) == ("Salmon", None)
        assert "- Salmon" in result.block and "~" not in result.block

    async def test_vision_failure_retries_once_on_primary(self):
        answers = {"vision": llm.ModelError("upstream_503", retryable=True, status=503),
                   "primary": MEAL}
        result, _client, model, events = await run(answers)
        assert model.roles == ["vision", "primary"]
        assert events == ["stash", "model:vision", "model:primary"]
        assert result.analysis is not None and result.analysis.kind == "meal"
        assert "PHOTO ANALYSIS (kind=meal, confidence=high)" in result.block

    async def test_primary_failure_returns_the_unreadable_block(self):
        answers = {"vision": llm.ModelError("upstream_503", retryable=True, status=503),
                   "primary": llm.ModelError("upstream_400", status=400)}
        result, _client, model, _events = await run(answers)
        assert model.roles == ["vision", "primary"]
        assert result.analysis is None and result.block == photos.UNREADABLE_BLOCK
        assert "photo could not be read" in result.block

    async def test_primary_is_not_retried_when_it_cannot_accept_images(self):
        checked: list[str] = []

        def accepts(role: str) -> bool:
            checked.append(role)
            return False

        answers = {"vision": llm.ModelError("upstream_503", status=503), "primary": MEAL}
        result, _client, model, _events = await run(answers, accepts_images=accepts)
        assert model.roles == ["vision"] and checked == ["primary"]
        assert result.block == photos.UNREADABLE_BLOCK

    async def test_fridge_block_instructs_pantry_notes_and_meal_ideas(self):
        result, _client, _model, _events = await run({"vision": FRIDGE})
        assert result.analysis is not None and result.analysis.kind == "fridge"
        assert result.block.startswith("PHOTO ANALYSIS (kind=fridge, confidence=medium)")
        assert "What the camera shows: Top shelf and a drawer" in result.block
        assert "Visible items: Eggs (300 g), Spinach (100 g)" in result.block
        assert "FRIDGE/PANTRY" in result.block and "do NOT log it as a meal" in result.block
        assert "pantry notes" in result.block and "2-3 realistic meals" in result.block
        assert 'source="photo"' not in result.block

    async def test_other_kind_just_answers_the_question(self):
        result, _client, _model, _events = await run({"vision": OTHER})
        assert result.analysis is not None and result.analysis.kind == "other"
        assert result.block.startswith("PHOTO ANALYSIS (kind=other, confidence=high)")
        assert "not food" in result.block and "Respond to whatever the user asked" in result.block
        assert 'source="photo"' not in result.block and "FRIDGE/PANTRY" not in result.block

    async def test_label_kind_is_normalized_to_other(self):
        raw = answer(kind="label", description="Nutrition panel: 120 kcal per 100 g",
                     confidence="high", note="Per 100 g printed")
        result, _client, _model, _events = await run({"vision": raw})
        assert result.analysis is not None and result.analysis.kind == "other"
        assert result.block.startswith("PHOTO ANALYSIS (kind=other, confidence=high)")
        assert "What the camera shows: Nutrition panel" in result.block
        assert "not food" in result.block and 'source="photo"' not in result.block


class ModelRoleAdapter(unittest.IsolatedAsyncioTestCase):
    async def test_model_call_resolves_roles_and_wires_the_picture(self):
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": MEAL}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            })

        settings = Settings(
            api_key="fixture",
            primary=Backend(url="http://primary.test/v1", model="primary-model"),
            fallback=Backend(url="http://fallback.test/v1", model="fallback-model"),
        )
        saved = model_settings.ModelSettings(
            role_endpoints={"primary": "primary", "fallback": "fallback", "vision": "fallback"},
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     trust_env=False) as client:
            call = photos.model_call(client, settings, saved)
            messages = photos.build_messages("PROMPT", IMAGE)
            assert await call("vision", messages) == MEAL
            assert await call("primary", messages) == MEAL
        assert [(request.url.host, json.loads(request.content)["model"]) for request in seen] == [
            ("fallback.test", "fallback-model"), ("primary.test", "primary-model")]
        body = json.loads(seen[0].content)
        assert body["max_tokens"] == photos.PHOTO_MAX_TOKENS
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert body["messages"][0]["content"] == [
            {"type": "text", "text": "PROMPT"},
            {"type": "image_url", "image_url": {"url": IMAGE}},
        ]
