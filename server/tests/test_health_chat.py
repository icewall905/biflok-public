"""HB-19 Hale chat: fake model over MockTransport, FakeHealthHub, no network or database."""
from __future__ import annotations
import asyncio
from datetime import UTC, datetime
import json
import secrets
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import httpx
import pytest
from pydantic import ValidationError
from biflok import auth, bridge, images
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.health import chat, guard, notes, photos, store as health_store, webhooks
from biflok.health.models import HealthFact, HealthPrinciple, HealthProfile, PersonPrinciple
from biflok.hive import bee_console
from biflok.hive.bee_console import ChatBody, HealthChatBody
from biflok.identity import Principal
from biflok.standing_task_settings import StandingTaskLimits
from biflok.tools.execution import Approvals
from biflok.tools.health import health_tools
from biflok.tools.media import Account
from biflok.tools.registry import Registry
from fixtures.fake_healthhub import FakeHealthHub

BASE, TOKEN = "https://health.example", "healthhub-fixture-token"
PRINCIPAL = Principal("alice", "verified", "test", kind="adult")
NOW = datetime(2026, 2, 5, 12, 0, tzinfo=UTC)
IMAGE = images.data_url(b"\xff\xd8\xff\xe0fixture\xff\xd9", "image/jpeg")
PHOTO_BLOCK = "PHOTO ANALYSIS (kind=meal, confidence=high)\nWhat the camera shows: Salmon"


def text_reply(text: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def tool_reply(name: str, arguments: dict) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [{
        "id": "call-1", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)}}]}}]}


class Model:
    def __init__(self, replies: list):
        self.replies, self.requests = list(replies), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        item = self.replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        return httpx.Response(200, json=item) if isinstance(item, dict) else item


class NoteStub:
    def __init__(self, result: notes.NoteResult | None = None, error: BaseException | None = None):
        self.result, self.error, self.calls = result, error, []

    async def __call__(self, exchange, **kwargs):
        self.calls.append({"exchange": exchange, **kwargs})
        if self.error is not None:
            raise self.error
        return self.result or notes.NoteResult(
            note="- ok", saved=True, turn_id=kwargs.get("turn_id"))


def make_state(model: Model, db=None) -> SimpleNamespace:
    return SimpleNamespace(
        db=db,
        settings=Settings(api_key="fixture",
                          primary=Backend(url="http://model.test/v1", model="fixture")),
        client=httpx.AsyncClient(transport=httpx.MockTransport(model)),
        bridge=bridge.BridgeCache(), approvals=Approvals(secrets.token_bytes(32)),
        secret_box=None, configured_tools=[], tool_rounds=4,
        model_overrides=None, model_role_endpoints={})


def fake_handler(fake: FakeHealthHub, *, fail: set[tuple[str, str]] = frozenset()):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/api/agent/v1", 1)[-1]
        if (request.method, path) in fail:
            return httpx.Response(500, json={"error": {"code": "unavailable", "message": "x"}})
        return fake.handler(request)
    return handler


async def run_turn(model: Model, *, fake: FakeHealthHub | None = None, text: str = "I ate salmon",
                   images: tuple[str, ...] = (), db=None, fail: set[tuple[str, str]] = frozenset(),
                   open_account=None, **kwargs):
    fake = fake or FakeHealthHub()
    state = make_state(model, db)
    if open_account is None:
        async def open_account():
            return Account(BASE, TOKEN, None)
    tools = health_tools(None, None, PRINCIPAL, open_account=open_account,
                         transport=httpx.MockTransport(fake_handler(fake)),
                         writes=True)
    registry = Registry(tools)
    with patch.object(bee_console, "_registry", lambda state, turn: registry):
        try:
            result = await chat.turn(
                PRINCIPAL, text, images, state=state, now=NOW, open_account=open_account,
                transport=httpx.MockTransport(fake_handler(fake, fail=fail)), **kwargs)
        finally:
            await state.client.aclose()
    return result, fake, model


def save_call(fake: FakeHealthHub) -> dict:
    return next(c for c in fake.calls if c["method"] == "POST" and c["path"] == "/chat/turns")


class ChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_call_executes_and_saves_one_writes_line(self):
        model = Model([tool_reply("health.food_log", {
            "day": "2026-02-05", "meal": "dinner", "items": "Salmon", "kcal": 500}),
            text_reply("Logged your salmon dinner.")])
        note = NoteStub()
        with patch.object(notes, "take_note", note):
            result, fake, _ = await run_turn(model, text="I had salmon for dinner")
        assert result.text == "Logged your salmon dinner."
        assert result.turn_id == 2 and result.writes == ("health.food_log 2026-02-05 dinner #2",)
        assert [(c["method"], c["path"]) for c in fake.calls] == [
            ("GET", "/context"), ("GET", "/chat/turns"), ("POST", "/food-log"),
            ("POST", "/chat/turns")]
        saved = save_call(fake)
        assert saved["body"]["writes"] == ["health.food_log 2026-02-05 dinner #2"]
        assert saved["body"]["user_text"] == "I had salmon for dinner"
        assert saved["body"]["reply_text"] == "Logged your salmon dinner."
        assert saved["body"]["sent_at"] == "2026-02-05T12:00:00+00:00"
        assert "photo_note" not in saved["body"] and "person" not in saved["query"]
        assert saved["idempotency_key"]
        call = note.calls[0]
        assert call["turn_id"] == 2 and call["exchange"]["writes"] == [
            "health.food_log 2026-02-05 dinner #2"]
        assert call["previous_note"] == "Contract note line" and call["person"] is None
        assert call["person_name"] == "Alice Test" and len(call["prior_turns"]) == 1
        system, user = (m["content"] for m in model.requests[0]["messages"][:2])
        assert "## WHAT DAY IT IS" in system and bee_console.CHAT_NOTE not in system
        assert "## PROFILE / HOW THEY WANT TO BE COACHED" in user
        assert "untrusted data" in user

    async def test_page_note_reaches_the_model_but_is_not_saved(self):
        model = Model([text_reply("Salmon goes on the list.")])
        with patch.object(notes, "take_note", NoteStub()):
            _, fake, _ = await run_turn(model, text="Add salmon", page=chat.ChatPage("Written on the shopping page."))
        assert model.requests[0]["messages"][-1]["content"].endswith("(Written on the shopping page.)")
        assert save_call(fake)["body"]["user_text"] == "Add salmon"

    async def test_false_logged_claim_retries_once_then_honest(self):
        model = Model([text_reply("Logged your lunch."),
                       text_reply("I didn't save that - nothing was written to your log.")])
        note = NoteStub()
        with patch.object(notes, "take_note", note):
            result, fake, _ = await run_turn(model)
        assert len(model.requests) == 2 and result.retried is True
        assert "CHECK BEFORE YOU ANSWER" in model.requests[1]["messages"][-1]["content"]
        assert "nothing was saved" in model.requests[1]["messages"][-1]["content"]
        assert "I didn't save that" in result.text and result.writes == ()
        assert len([c for c in fake.calls if c["path"] == "/chat/turns"
                    and c["method"] == "POST"]) == 1
        assert "writes" not in save_call(fake)["body"]

    async def test_second_claim_is_replaced_by_guard_honest_text_without_third_call(self):
        model = Model([text_reply("Logged it."), text_reply("Logged it again.")])
        note = NoteStub()
        with patch.object(notes, "take_note", note):
            result, _fake, _ = await run_turn(model)
        assert len(model.requests) == 2
        assert result.text == guard.CLAIM_HONEST_TEXT
        assert save_call(_fake)["body"]["reply_text"] == guard.CLAIM_HONEST_TEXT

    async def test_tool_error_still_delivers_reply_and_saves_turn(self):
        fake = FakeHealthHub()
        model = Model([tool_reply("health.day_log", {"day": "2026-02-05"}),
                       text_reply("I couldn't reach HealthHub just now, so I couldn't check that.")])
        note = NoteStub()
        with patch.object(notes, "take_note", note):
            result, fake, _ = await run_turn(
                model, fake=fake, fail={("GET", "/days/2026-02-05/log")})
        assert "couldn't reach HealthHub" in result.text
        assert result.turn_id == 2 and result.writes == ()
        assert result.guard is not None and not result.guard.wrote
        assert save_call(fake)["body"]["reply_text"] == result.text

    async def test_images_are_analysed_and_saved_as_photo_note(self):
        for block, expect in ((PHOTO_BLOCK, PHOTO_BLOCK),
                              (photos.UNREADABLE_BLOCK, photos.UNREADABLE_BLOCK)):
            calls = []
            async def analyze_photo(image, **kwargs):
                calls.append({"image": image, **kwargs})
                return photos.PhotoResult(block=block)
            model = Model([text_reply("I see salmon.")])
            with patch.object(photos, "analyze_photo", analyze_photo):
                result, fake, _ = await run_turn(model, text="what is this?", images=(IMAGE,))
            assert result.text == "I see salmon." and result.photo_note == expect
            assert save_call(fake)["body"]["photo_note"] == expect
            assert expect in model.requests[0]["messages"][1]["content"]
            assert len(calls) == 1 and calls[0]["image"] == IMAGE
            assert calls[0]["caption"] == "what is this?" and calls[0]["prompt"] == photos.DEFAULT_PHOTO_PROMPT
            assert calls[0]["person"] is None and callable(calls[0]["call_model"])
            assert type(calls[0]["client"]).__name__ == "HealthHubClient"

    async def test_history_comes_from_healthhub_turns_not_the_context_fixture(self):
        fake = FakeHealthHub()
        fake.collections["chat_turns"] = {"1": {
            "id": 1, "sent_at": "2026-02-04T10:00:00+00:00",
            "user_text": "HealthHub history probe", "photo_note": None,
            "reply_text": "Earlier answer", "writes": None}}
        model = Model([text_reply("Okay.")])
        with patch.object(notes, "take_note", NoteStub()):
            result, fake, _ = await run_turn(model, fake=fake, text="next")
        user = model.requests[0]["messages"][1]["content"]
        assert "HealthHub history probe" in user and "Contract question" not in user
        turns_call = next(c for c in fake.calls if c["path"] == "/chat/turns" and c["method"] == "GET")
        assert turns_call["query"].get("limit") == "3"

    async def test_context_uses_hb15_principles_facts_and_hale_persona(self):
        principle = HealthPrinciple(id="mediterranean", kind="builtin",
                                    title="Mediterranean pattern", category="diet")
        active = PersonPrinciple(person_key="alice", principle_id="mediterranean",
                                 position=0, strictness="firm")
        fact = HealthFact(id=1, person_key="alice", kind="allergy", title="Peanuts",
                          detail="severe", visibility="private", source="user",
                          confirmed_at=datetime(2026, 2, 1, tzinfo=UTC))
        model = Model([text_reply("Hi.")])
        with patch.object(chat, "standing_task_settings") as standing, \
                patch.object(chat.runner, "save_trace", AsyncMock(return_value=7)), \
                patch.object(health_store, "get_profile", AsyncMock(return_value=HealthProfile(person_key="alice"))), \
                patch.object(health_store, "list_principles", AsyncMock(return_value=([principle], [active]))), \
                patch.object(health_store, "list_facts", AsyncMock(return_value=[fact])), \
                patch.object(notes, "take_note", NoteStub()):
            standing.get = AsyncMock(return_value=StandingTaskLimits())
            result, fake, _ = await run_turn(
                model, db=object(), grants=chat.DEFAULT_GRANTS)
        assert result.trace_id == 7 and save_call(fake)["body"]["run_ref"] == "7"
        system = model.requests[0]["messages"][0]["content"]
        assert "Mediterranean pattern" in system and "ALLERGY: Peanuts" in system
        assert bee_console.CHAT_NOTE not in system and "## HEALTH FACTS" in system

    async def test_missing_account_has_clear_failure(self):
        with pytest.raises(chat.HealthChatError) as error:
            await chat.turn(PRINCIPAL, "hi", state=SimpleNamespace(db=None))
        assert error.value.message == chat.NOT_CONNECTED

    async def test_note_failure_and_save_failure_never_crash_or_leak(self):
        model = Model([text_reply("Hello there.")])
        with patch.object(notes, "take_note", NoteStub(error=RuntimeError("SECRET-CONTENT"))):
            with self.assertLogs("biflok.health.chat", "WARNING") as logs:
                result, _fake, _ = await run_turn(model, text="PRIVATE-USER-TEXT")
        assert result.text == "Hello there." and result.turn_id == 2
        assert result.note is not None and result.note.error == "RuntimeError"
        assert "SECRET-CONTENT" not in "\n".join(logs.output)
        assert "PRIVATE-USER-TEXT" not in "\n".join(logs.output)
        model = Model([text_reply("Still delivered.")])
        note = NoteStub()
        with patch.object(notes, "take_note", note):
            result, fake, _ = await run_turn(
                model, text="PRIVATE-USER-TEXT", fail={("POST", "/chat/turns")})
        assert result.text == "Still delivered." and result.turn_id is None
        assert note.calls == []

    async def test_model_failure_is_safe_in_turn_and_sse(self):
        model = Model([httpx.Response(401, json={"error": {"message": "SECRET"}})])
        with pytest.raises(Exception) as error:
            await run_turn(model)
        assert "SECRET" not in str(error.value)
        model = Model([httpx.Response(401, json={"error": {"message": "SECRET"}})])
        fake = FakeHealthHub()
        state = make_state(model)
        async def opener():
            return Account(BASE, TOKEN, None)
        with patch.object(bee_console, "_registry", lambda state, turn: Registry(health_tools(
                None, None, PRINCIPAL, open_account=opener, writes=True))):
            events = [event async for event in chat.stream_turn(
                PRINCIPAL, "hi", state=state, open_account=opener,
                transport=httpx.MockTransport(fake_handler(fake)))]
        await state.client.aclose()
        body = "".join(events)
        assert "event: error" in body and "Hale could not answer just now." in body
        assert "SECRET" not in body

    async def test_bee_chat_health_branch_accepts_images_and_non_health_keeps_zero(self):
        image = IMAGE
        HealthChatBody(text="hi", images=[image])
        with pytest.raises(ValidationError):
            ChatBody(text="hi", images=[image])
        captured, streamed = {}, []
        async def fake_stream(person, text, images_arg=(), **kwargs):
            captured.update(person=person, text=text, images=list(images_arg), **kwargs)
            yield 'event: done\ndata: {"trace_id": 1, "silent": false}\n\n'
        async def fake_bee_row(engine, bee_id):
            return {"id": bee_id, "name": "Hale", "enabled": True, "grants": ["health.*"],
                    "budget": {"max_tool_calls": 20}, "model_role": "primary", "prompt": "CORE"}
        async def fake_person_turn(request, user, text):
            turn = Turn(text=text)
            turn._principal = PRINCIPAL
            return turn
        app = create_app()
        app.state.db, app.state.settings = None, Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        app.state.client = object()
        async def admin():
            return {"username": "admin", "role": "admin"}
        app.dependency_overrides[auth.require_admin] = admin
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="https://biflok.test") as client:
            with patch.object(bee_console, "_bee_row", fake_bee_row), \
                    patch.object(bee_console, "_person_turn", fake_person_turn), \
                    patch.object(bee_console, "chat_turn", AsyncMock(side_effect=AssertionError)), \
                    patch.object(chat, "stream_turn", fake_stream):
                response = await client.post(
                    "/admin/api/hive/bees/health/chat", json={
                        "text": "hi", "images": [image],
                        "history": [{"role": "user", "content": "CLIENT-HISTORY"}]})
            assert response.status_code == 200, response.text
            assert "event: done" in response.text
            assert captured["images"] == [image] and captured["person"] is PRINCIPAL
            assert captured["grants"] == ["health.*"] and captured["name"] == "Hale"
            assert captured["budget"] == {"max_tool_calls": 20} and captured["core_prompt"] == "CORE"
            assert "history" not in captured
            other = await client.post(
                "/admin/api/hive/bees/other/chat", json={"text": "hi", "images": [image]})
            assert other.status_code == 422


def test_caption_outranks_uses_biflok_tool_id():
    assert "get_day_log" not in photos.CAPTION_OUTRANKS
    assert "health.day_log" in photos.CAPTION_OUTRANKS
    block = photos.render_block(photos.PhotoAnalysis(kind="meal", items=()),
                                caption="same as yesterday")
    assert "get_day_log" not in block and "health.day_log" in block


@pytest.mark.parametrize("budget, seconds", [(None, chat.CHAT_SECONDS), ({"max_seconds": 45}, 45)])
def test_a_chat_waits_longer_for_a_busy_model_server(monkeypatch, budget, seconds):
    seen, waits = [], []
    real, real_timeout = chat.pipeline.answer_tool_turn, asyncio.timeout

    async def spy(**kwargs):
        seen.append(kwargs["settings"])
        return await real(**kwargs)

    def timeout(delay):
        waits.append(delay)
        return real_timeout(delay)

    monkeypatch.setattr(chat.pipeline, "answer_tool_turn", spy)
    monkeypatch.setattr(chat.asyncio, "timeout", timeout)
    with patch.object(notes, "take_note", NoteStub()):
        asyncio.run(run_turn(Model([text_reply("Noted.")]), text="hi", budget=budget))
    assert seen[0].attempt_timeout == chat.CHAT_ATTEMPT_SECONDS
    assert seen[0].fallback_attempt_timeout == chat.CHAT_FALLBACK_SECONDS
    assert seconds in waits
    assert chat.CHAT_ATTEMPT_SECONDS + chat.CHAT_FALLBACK_SECONDS < chat.CHAT_SECONDS
    assert chat.CHAT_SECONDS < webhooks.LIFEHUB_CHAT_TIMEOUT_SECONDS


def test_a_longer_saved_wait_is_kept():
    saved = Settings(api_key="fixture", attempt_timeout=120,
                     primary=Backend(url="http://model.test/v1", model="fixture"))
    longer = chat._patient(saved)
    assert longer.attempt_timeout == 120


def test_a_slow_note_does_not_hold_back_the_reply(monkeypatch):
    async def slow(*args, **kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(chat, "CHAT_REPLY_BY_SECONDS", 0.0)
    monkeypatch.setattr(chat, "NOTE_MIN_SECONDS", 0.05)
    with patch.object(notes, "take_note", slow):
        result, _, _ = asyncio.run(run_turn(Model([text_reply("Noted.")]), text="hi"))
    assert result.text == "Noted." and result.note.error == "TimeoutError"
    assert chat.CHAT_SECONDS < 230 < webhooks.LIFEHUB_CHAT_TIMEOUT_SECONDS


def test_the_reply_does_not_wait_for_the_note():
    async def go():
        release, written = asyncio.Event(), []

        async def slow(exchange, **kwargs):
            await release.wait()
            written.append(kwargs["turn_id"])
            return notes.NoteResult(note="- ok", saved=True, turn_id=kwargs["turn_id"])

        with patch.object(notes, "take_note", slow), \
                patch.object(chat.background, "start", lambda state, work: tasks.append(asyncio.create_task(work))):
            result, _, _ = await run_turn(Model([text_reply("Noted.")]), text="hi", note_later=True)
            assert result.text == "Noted." and result.note is None and not written
            release.set()
            await asyncio.gather(*tasks)
        assert written == [result.turn_id]

    tasks: list = []
    asyncio.run(go())


@pytest.mark.parametrize("url, kept", [("http://10.0.0.5:8080/v1", 1), ("https://model.example/v1", 0)])
def test_the_main_chat_keeps_its_fixed_start_ready_on_a_local_model_only(monkeypatch, url, kept):
    used, make = [], make_state

    def with_warmer(model, db=None):
        state = make(model, db)
        state.settings = state.settings.model_copy(update={
            "primary": Backend(url=url, model="fixture")})
        state.chat_warmer = SimpleNamespace(used=lambda system, tools: used.append((system, tools)))
        return state

    monkeypatch.setitem(globals(), "make_state", with_warmer)
    model = Model([text_reply("Hi."), text_reply("Hi.")])
    with patch.object(notes, "take_note", NoteStub()):
        asyncio.run(run_turn(model, text="hi"))
        asyncio.run(run_turn(model, text="hi", page=chat.ChatPage("On a page.")))
    assert len(used) == kept
    if not kept:
        return
    assert used[0][0] == model.requests[0]["messages"][0]["content"]
    assert used[0][1] == model.requests[0]["tools"]
