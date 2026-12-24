"""A weather-only turn the prompt's brief already answers gets one small round (turns 1591, 1974)."""

import asyncio
import json
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from biflok import conversation, lean_weather, llm
from biflok.config import Backend, Settings
from biflok.routing.engine import RouteResult

BRIEF = "<weather>\nNow: 5 °C, broken clouds\nTomorrow: high 6 °C, low 3 °C, overcast\n</weather>"


def route(capabilities=("weather",), reason="keyword", margin=0.82):
    return RouteResult(lane="tier1", expert="research", capabilities=list(capabilities), reason=reason,
                       margin=margin, addressed_by="request")


@pytest.mark.parametrize("text", ["What's the weather like right now?", "What will the weather be like today?"])
def test_the_real_weather_turns_are_lean(text):
    trace = SimpleNamespace(route=route(), weather_briefed=True)
    assert lean_weather.chosen(trace, text)


@pytest.mark.parametrize("trace, text", [
    # Weather and something else: the normal path with its tools.
    (SimpleNamespace(route=route(("weather", "home_control")), weather_briefed=True),
     "What's the weather like and turn on the lights"),
    # No brief in the prompt: only the tool knows.
    (SimpleNamespace(route=route(), weather_briefed=False), "What's the weather like right now?"),
    # Not sure enough of the route.
    (SimpleNamespace(route=route(margin=0.6), weather_briefed=True), "What's the weather like right now?"),
    (SimpleNamespace(route=route(reason="classifier"), weather_briefed=True), "What's the weather like right now?"),
    # Another place or another day than the brief covers.
    (SimpleNamespace(route=route(), weather_briefed=True), "What's the weather like in Paris?"),
    (SimpleNamespace(route=route(), weather_briefed=True), "Will it rain on Friday?"),
    (SimpleNamespace(route=None, weather_briefed=True), "What's the weather like right now?"),
])
def test_anything_else_takes_the_normal_path(trace, text):
    assert not lean_weather.chosen(trace, text)


def test_the_lean_round_asks_for_no_tools_no_thinking_and_a_short_cap():
    sent: list[dict] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"Cloudy."}}]}\n\n'
                                           b'data: [DONE]\n\n')

    async def go():
        settings = Settings(api_key="fixture", primary=Backend(url="http://lean.test/v1", model="m"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            messages = [{"role": "user", "content": "weather?"}]
            lean = [part async for part in lean_weather.stream(
                llm.stream_answer(client, settings, messages, lambda *a: None))]
            plain = [part async for part in llm.stream_answer(client, settings, messages, lambda *a: None)]
        return lean, plain

    lean, plain = asyncio.run(go())
    assert lean == plain == ["Cloudy."]
    assert "tools" not in sent[0]
    assert sent[0]["max_tokens"] == lean_weather.MAX_TOKENS
    assert sent[0]["chat_template_kwargs"] == {"enable_thinking": False}
    # The option does not leak into the next call.
    assert sent[1]["max_tokens"] != lean_weather.MAX_TOKENS


def setting_up(monkeypatch, *, capabilities):
    state = SimpleNamespace(
        settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
        db=None, client=None, background=set(),
        recent_turns=SimpleNamespace(reply=lambda *args: None),
        continuity=SimpleNamespace(remember=lambda *args: None),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    prefs = conversation.conversation_settings.ConversationSettings().model_copy(update={
        "hold_after_seconds": 0, "handoff_after_seconds": 20,
    })
    diagnostics: list[tuple] = []

    async def prepare(self, turn, request, **kwargs):
        self.weather_briefed = True
        return 1, [{"role": "system", "content": "Fixture."}, {"role": "user", "content": turn.text + BRIEF}], \
            prefs, None

    async def save(self, *args, **kwargs):
        return 7

    async def route_turn(current, state, messages, trace, direct):
        trace.route = route(capabilities)
        return False

    monkeypatch.setattr(conversation.TurnTrace, "prepare", prepare)
    monkeypatch.setattr(conversation.TurnTrace, "save", save)
    monkeypatch.setattr(conversation.TurnTrace, "diagnostic",
                        lambda self, stage, **detail: diagnostics.append((stage, detail)))
    record = conversation.TurnTrace.record

    def recorded(self, stage, started, outcome="ok"):
        diagnostics.append(("span:" + stage, {}))
        record(self, stage, started, outcome)

    monkeypatch.setattr(conversation.TurnTrace, "record", recorded)
    monkeypatch.setattr(conversation, "direct_reply", AsyncMock(return_value=None))
    monkeypatch.setattr(conversation, "route_turn", route_turn)
    offered: list = []
    monkeypatch.setattr(conversation, "tools_for_turn", lambda *args, **kwargs: offered.append(1))
    asked: list[tuple] = []

    async def model(client, settings, messages, record, **kwargs):
        asked.append((llm.stream_options.get(), messages[0]["content"]))
        yield "Cloudy and 5 degrees."

    monkeypatch.setattr(conversation, "stream_answer", model)
    return request, diagnostics, offered, asked


def answer(monkeypatch, text, capabilities):
    request, diagnostics, offered, asked = setting_up(monkeypatch, capabilities=capabilities)

    async def go():
        turn = conversation.Turn(text=text, satellite_id="assist_satellite.office")
        async with aclosing(await conversation.stream_turn(turn, request)) as events:
            return [part async for part in events]

    parts = asyncio.run(go())
    assert any("Cloudy and" in part for part in parts), parts
    return diagnostics, offered, asked


def test_a_weather_only_turn_gets_no_tools_and_a_lean_round(monkeypatch):
    diagnostics, offered, asked = answer(monkeypatch, "What will the weather be like today?", ["weather"])
    assert offered == []
    options, system = asked[0]
    assert options == {"thinking": False, "max_tokens": lean_weather.MAX_TOKENS}
    assert lean_weather.PROMPT in system
    assert ("route.lean_weather", {"max_tokens": lean_weather.MAX_TOKENS}) in diagnostics
    # The pre-route work is traced, so its time is no longer unaccounted for.
    stages = [stage for stage, _ in diagnostics]
    assert "span:route.split" in stages and "span:route.direct" in stages


def test_a_mixed_turn_keeps_the_normal_path(monkeypatch):
    diagnostics, offered, asked = answer(monkeypatch, "What will the weather be like today?",
                                         ["weather", "home_control"])
    assert offered == [1]
    assert asked[0][0] is None and lean_weather.PROMPT not in asked[0][1]
    assert all(stage != "route.lean_weather" for stage, _ in diagnostics)


def test_home_entity_reads_are_traced(monkeypatch):
    request, diagnostics, offered, asked = setting_up(monkeypatch, capabilities=["weather"])
    for module, name in [(conversation.home_control, "light_entities"), (conversation.home_scripts, "script_entities"),
                         (conversation.home_vacuum, "vacuum_entities")]:
        monkeypatch.setattr(module, name, AsyncMock(return_value=[]))

    async def go():
        turn = conversation.Turn(text="What will the weather be like today?", satellite_id="assist_satellite.office")
        async with aclosing(await conversation.stream_turn(turn, request, allow_home_control=True)) as events:
            return [part async for part in events]

    asyncio.run(go())
    stages = [stage for stage, _ in diagnostics]
    assert {"span:home.lights", "span:home.scripts", "span:home.vacuums"} <= set(stages)
