"""Voice questions share one start, sent once and kept read by the model server."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from biflok import conversation, pipeline, prompt_cache
from biflok.config import Backend, Settings
from biflok.llm import InteractiveGate, endpoint_slots

TOOLS = [{"type": "function", "function": {"name": "date.calculate", "description": "d", "parameters": {}}}]


@pytest.fixture(autouse=True)
def quiet_house(monkeypatch):
    """No turn of another test counts as somebody waiting."""
    monkeypatch.setattr(prompt_cache, "interactive_gate", InteractiveGate())


def trace_with_context(before: str, context: str) -> tuple[conversation.TurnTrace, list[dict]]:
    trace = conversation.TurnTrace()
    rest = f"\n\n<turn_context>\n\n{context}\n</turn_context>\n\n<memory>\nremembered\n</memory>"
    user = {"role": "user", "content": before + rest}
    trace.pending_user = (user, rest[:conversation.CONTEXT_START_CHARS])
    trace.pending_speaker = (
        SimpleNamespace(), None, SimpleNamespace(trust="household", person_key=None), conversation.Turn(text=before),
        {"trust": "household"}, "Mycroft", None, 5)
    return trace, [{"role": "system", "content": "s"}, user]


def test_the_turn_context_is_sent_once_after_the_router_added_to_it(monkeypatch):
    async def nobody(*args, **kwargs):
        return SimpleNamespace(text="", rule_ids=())

    monkeypatch.setattr(conversation.person_context, "block", nobody)
    trace, messages = trace_with_context("Will it rain?", "Current local time: Tuesday 22 December 2026, 16:00. " * 3)
    pipeline.add_context(messages, "\n\nRouting guidance: weather")
    asyncio.run(trace.read_speaker())
    content = messages[-1]["content"]
    assert content.count("<turn_context>") == content.count("</turn_context>") == content.count("<speaker>") == 1
    assert content.count("Routing guidance: weather") == 1 and content.count("remembered") == 1
    assert content.startswith("Will it rain?\n\n<speaker>")
    assert content.index("</speaker>") < content.index("<turn_context>") < content.index("Routing guidance")


def test_the_speaker_block_still_fills_the_gap_when_nothing_was_added(monkeypatch):
    async def nobody(*args, **kwargs):
        return SimpleNamespace(text="", rule_ids=())

    monkeypatch.setattr(conversation.person_context, "block", nobody)
    trace, messages = trace_with_context("Hi", "Current local time: now. " * 5)
    messages[-1]["content"] = messages[-1]["content"].replace("Hi", "What is left", 1)
    asyncio.run(trace.read_speaker())
    assert messages[-1]["content"].startswith("What is left\n\n<speaker>")
    assert messages[-1]["content"].count("<turn_context>") == 1


def warmer_and_state(requests: list, status: int = 200):
    def model(request):
        requests.append(json.loads(request.content))
        return httpx.Response(status, json={"choices": [{"message": {"content": "o"}}]})

    backend = Backend(url="http://warm.test/v1", model="fixture", max_streams=2)
    state = SimpleNamespace(settings=Settings(api_key="fixture", primary=backend),
                            client=httpx.AsyncClient(transport=httpx.MockTransport(model)))
    return prompt_cache.Warmer(), state, backend


def test_the_shared_start_is_read_once_until_it_is_due_again():
    async def go():
        requests: list = []
        warmer, state, _backend = warmer_and_state(requests)
        warmer.used("system", TOOLS)
        assert await warmer.read_due(state) == 1
        warmer.used("system", TOOLS)
        assert await warmer.read_due(state) == 0
        assert requests[0]["messages"][0] == {"role": "system", "content": "system"}
        assert requests[0]["tools"] == TOOLS and requests[0]["max_tokens"] == 1
        next(iter(warmer.shared.values())).read -= prompt_cache.REFRESH_SECONDS
        assert await warmer.read_due(state) == 1

    asyncio.run(go())


def test_reading_ahead_never_competes_with_a_turn():
    async def go():
        requests: list = []
        warmer, state, backend = warmer_and_state(requests)
        warmer.used("system", TOOLS)

        async def turn():
            return await warmer.read_due(state)

        assert await prompt_cache.interactive_gate.during(turn()) == 0
        slots = endpoint_slots(backend)
        async with slots, slots:
            assert await warmer.read_due(state) == 0
        assert requests == []

    asyncio.run(go())


def test_only_a_few_starts_are_kept_and_old_ones_are_let_go():
    async def go():
        requests: list = []
        warmer, state, _backend = warmer_and_state(requests)
        for number in range(prompt_cache.VARIANTS + 2):
            warmer.used(f"system {number}", TOOLS)
        assert len(warmer.shared) == prompt_cache.VARIANTS
        for entry in warmer.shared.values():
            entry.used -= prompt_cache.KEEP_SECONDS + 1
        assert await warmer.read_due(state) == 0 and not warmer.shared and not requests

    asyncio.run(go())


def test_a_personal_prompt_is_never_read_ahead_on_an_outside_model():
    async def go():
        requests: list = []
        _, state, _backend = warmer_and_state(requests)
        away = Backend(url="https://model.example/v1", model="fixture", max_streams=2)
        state.settings = state.settings.model_copy(update={"primary": away})
        warmer = prompt_cache.Warmer(local_only=True)
        warmer.used("system", TOOLS)
        assert await warmer.read_due(state) == 0 and requests == []

    asyncio.run(go())


def test_a_prompt_that_keeps_being_pushed_out_is_left_alone_for_a_while(monkeypatch):
    async def go():
        monkeypatch.setattr(prompt_cache, "MISSED_SECONDS", -1)
        _, state, _backend = warmer_and_state([])
        warmer = prompt_cache.Warmer(backs_off=True)
        warmer.used("system", TOOLS)
        entry = next(iter(warmer.shared.values()))
        for expected in (1, 1, 0):
            assert await warmer.read_due(state) == expected
            entry.read -= prompt_cache.REFRESH_SECONDS
        warmer.used("system", TOOLS)  # a question is a reason to try again
        assert await warmer.read_due(state) == 1

    asyncio.run(go())


def test_different_questions_start_with_the_same_tools():
    def ids(*names):
        return sorted(names, key=lambda name: pipeline.LEAD_ORDER.get(name, len(pipeline.LEAD_ORDER)))

    shared = ("date.calculate", "calculator.evaluate", *pipeline.HOME_READS, *pipeline.EVERYDAY_TOOLS)
    first = ids("vacuum_control", "followup.mark", *shared)
    second = ids("camera.snapshot", "memory.remember", *reversed(shared))
    assert first[:len(shared)] == second[:len(shared)] == list(shared)
    assert first[len(shared):] == ["followup.mark", "vacuum_control"]
    assert set(pipeline.CORE_TOOLS) <= set(pipeline.LEAD_ORDER)
