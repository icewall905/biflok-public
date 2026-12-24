"""Which tools a turn is offered: plural mail words and follow-ups."""

from types import SimpleNamespace

from biflok import conversation, pipeline
from biflok.config import Backend, Settings
from biflok.conversation import model_only_prompt
from biflok.pipeline import matching_tools
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.mail import mail_tools
from biflok.tools.policy import Approvals
from biflok.tools.registry import Registry


def offered(text: str) -> set[str]:
    return {tool.id for tool in matching_tools(mail_tools(), text)}


def test_plural_and_hyphenated_mail_words_offer_the_mail_tools():
    for text in ("what other mails have i gotten lately?", "Any new e-mails?", "check my emails",
                 "anything in my inbox", "read my messages",
                 "how many invoices are in my mailbox for the last year?"):
        assert offered(text) == {"mail.search", "mail.read"}, text


def test_a_bare_follow_up_offers_nothing_on_its_own_but_does_with_the_request_before_it():
    assert offered("Yes please") == set()
    assert offered("What is the latest mail I got?\nYes please") == {"mail.search", "mail.read"}


def test_a_turn_without_tools_is_told_not_to_invent_personal_data():
    prompt = model_only_prompt("base")
    assert "cannot read the person's mail, calendar" in prompt
    assert "instead of guessing" in prompt


def test_a_long_list_result_is_shortened_not_dropped():
    import json
    from biflok.pipeline import MAX_RESULT, fitted
    messages = [{"uid": n, "from": f"sender{n}@example.com", "subject": "x" * 150, "unread": False}
                for n in range(50)]
    payload = {"status": "read", "tool": "mail.search", "data": {"count": 50, "messages": messages}}
    result = fitted(payload, "mail.search")
    assert len(json.dumps(result)) <= MAX_RESULT
    assert result["data"]["truncated"] is True
    kept = result["data"]["messages"]
    assert kept and kept == messages[:len(kept)]
    assert result["data"]["omitted"] == 50 - len(kept)


def test_a_long_text_result_is_cut_not_dropped():
    import json
    from biflok.pipeline import MAX_RESULT, fitted
    result = fitted({"status": "read", "data": {"subject": "Hi", "text": "\u00e6" * 9000}}, "mail.read")
    assert len(json.dumps(result, ensure_ascii=False)) <= MAX_RESULT
    assert result["data"]["subject"] == "Hi" and result["data"]["truncated"] is True
    assert result["data"]["text"].startswith("\u00e6" * 100)


def test_a_long_result_with_nothing_to_cut_falls_back_to_the_marker():
    from biflok.pipeline import fitted
    assert fitted({"status": "read", "data": {"n": list(range(1))} | {f"k{i}": i for i in range(900)}},
                  "x") == {"status": "read", "tool": "x", "truncated": True}


def test_a_sender_search_without_a_day_looks_at_recent_mail_and_says_so():
    import asyncio
    from datetime import date, timedelta
    from biflok.tools.mail import TEXT_SEARCH_DAYS, SearchArguments

    calls = []

    class Box:
        async def search(self, **options):
            calls.append(options)
            return [{"uid": 1, "from": "Cloudflare", "subject": "certificate", "unread": False}]

        async def search_page(self, **options):
            return {"total": 1, "messages": await self.search(**options)}

    async def opener():
        return Box()

    search = next(tool for tool in mail_tools(opener) if tool.id == "mail.search")
    out = asyncio.run(search.handler(SearchArguments.model_validate({"from": "Cloudflare"})))
    assert calls[0]["since"] == date.today() - timedelta(days=TEXT_SEARCH_DAYS)
    assert out.data["searched_since"] == calls[0]["since"].isoformat()
    asyncio.run(search.handler(SearchArguments.model_validate({"from": "Cloudflare", "since": "2026-01-01"})))
    assert calls[1]["since"] == date(2026, 1, 1)
    asyncio.run(search.handler(SearchArguments.model_validate({"limit": 5})))
    assert calls[2]["since"] is None


def useful_runtime(*, widen_tools: bool = False) -> pipeline.Runtime:
    registry = Registry([mail_tools()[0]])
    return pipeline.Runtime(registry, Executor(registry, MemoryLedger(), Approvals(b"fixture")), Budget())


def turn_state(**settings) -> SimpleNamespace:
    return SimpleNamespace(
        client=None,
        settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                          tools_enabled=True, **settings),
    )


def test_a_narrowed_turn_keeps_a_way_to_offer_every_tool(monkeypatch):
    built = []

    def runtime_for(state, turn, *, widen_tools=False, **options):
        built.append(widen_tools)
        return useful_runtime(widen_tools=widen_tools)

    monkeypatch.setattr(pipeline, "runtime_for", runtime_for)
    turn = conversation.Turn(text="How many invoices came last month?")
    runtime = conversation.tools_for_turn(
        turn_state(), turn, turn, conversation.TurnTrace(), None,
        [{"role": "user", "content": turn.text}], 30, None,
    )
    assert runtime.widen_tools is not None
    runtime.widen_tools()
    assert built == [False, True]


def test_a_turn_that_already_offers_every_tool_has_nothing_to_widen(monkeypatch):
    monkeypatch.setattr(pipeline, "runtime_for", lambda *args, **options: useful_runtime())
    turn = conversation.Turn(text="How many invoices came last month?")
    runtime = conversation.tools_for_turn(
        turn_state(tool_selection="all"), turn, turn, conversation.TurnTrace(), None,
        [{"role": "user", "content": turn.text}], 30, None,
    )
    assert runtime.widen_tools is None


# Layered selection: keywords, the router's capabilities, decay leases and a small core,
# each recorded per tool so a miss can be audited.

import asyncio
import json as _json
from uuid import UUID

import httpx
import pytest

from biflok.conversation import Turn, TurnTrace
from biflok.conversation_settings import ConversationSettings
from biflok.identity import Principal
from biflok.routing.engine import RouteResult
from biflok.tools.registry import Tool, ToolArguments, ToolOutput
from test_pipeline import Trace, context, settings as loop_settings, streamed_text, streamed_tool_call, \
    text_reply, tool_call
from test_tool_keywords import KeywordTests


def routed(expert, capabilities, reason="keyword", classifier=None, lane="tier1") -> TurnTrace:
    trace = TurnTrace()
    trace.route = RouteResult(lane=lane, expert=expert, capabilities=capabilities, reason=reason,
                              classifier=classifier)
    return trace


def layered(text: str, trace, *, mode: str = "keywords", number: int = 1, client=None):
    state = KeywordTests.state(client)
    state.settings = state.settings.model_copy(update={"tool_selection": mode})
    return state, layered_runtime(state, text, trace, number)


def layered_runtime(state, text, trace, number):
    turn = Turn(text=text, user_id="allowed", bridge_id="fixture", conversation_id="chat",
                turn_id=UUID(int=number))
    turn._principal = Principal("fixture", "verified", "ha_user", kind="adult")
    return pipeline.runtime_for(state, turn, request_text=text, trace=trace)


@pytest.mark.parametrize("mode", ["keywords", "decay"])
def test_the_routers_capability_offers_the_house_reads_the_words_never_named(mode):
    # "Anything I should close before bed?" names no sensor word; the router read openings.
    _, runtime = layered("Anything I should close before bed?", routed("home", ["openings"]), mode=mode)
    assert {"ha.state", "ha.find", "ha.history"} <= set(runtime.registry.tools)
    assert "capability" in runtime.selection["ha.find"]
    _, unrouted = layered("Anything I should close before bed?", TurnTrace(), mode=mode)
    assert "ha.find" not in unrouted.registry.tools


def test_each_offered_tool_says_why_it_was_chosen():
    _, runtime = layered("Turn off the office light", routed("home", ["lights"]))
    assert runtime.selection["light_control"] == ("keyword", "capability")
    assert runtime.selection["date.calculate"] == ("core",)
    assert set(runtime.selection) == set(runtime.registry.tools)


def test_a_routed_turn_keeps_the_small_core_and_small_talk_does_not():
    _, runtime = layered("In Denmark, Christmas is on the twenty-fourth.", routed("generalist", ["general"]))
    assert {"date.calculate", "calculator.evaluate"} <= set(runtime.registry.tools)
    assert len(pipeline.CORE_TOOLS) <= 6
    _, chat = layered("good morning", routed("chat", ["chitchat"]))
    assert chat.registry.tools == {}


def test_an_unavailable_classifier_still_gets_the_keyword_routers_capabilities_not_every_tool():
    # Turns 2169/2170: the classifier failed and the generalist took the turn.
    trace = routed("generalist", ["general"], reason="fallback", classifier="unavailable")
    _, runtime = layered("Is the telly still going?", trace, mode="decay")
    offered = set(runtime.registry.tools)
    assert {"ha.state", "ha.find"} <= offered
    assert "capability" in runtime.selection["ha.find"]
    assert len(offered) < 15
    assert "web_search" not in offered


def test_decay_leases_capability_tools_for_the_following_turns():
    state, first = layered("Anything I should close before bed?", routed("home", ["openings"]), mode="decay")
    assert "ha.find" in first.registry.tools
    for number in range(2, 7):
        runtime = layered_runtime(state, "and the other one?", routed("generalist", ["general"]), number)
        assert "ha.find" in runtime.registry.tools, number
        assert runtime.selection["ha.find"] == ("lease",)
    assert "ha.find" not in layered_runtime(state, "and the other one?", routed("generalist", ["general"]), 7) \
        .registry.tools


# Unknown-tool safety net and widening on a claimed missing tool.

class Empty(ToolArguments):
    pass


def loop_runtime(*, allow: bool = True):
    calls = []

    async def door(arguments: Empty) -> ToolOutput:
        calls.append("door")
        return ToolOutput({"state": "closed"})

    async def unlock(arguments: Empty) -> ToolOutput:
        calls.append("unlock")
        return ToolOutput({"ok": True}, verified=True)

    narrow_tools = [Tool("ha.state", "Read a state.", Empty, door, "read")]
    full_tools = [*narrow_tools, Tool("ha.find", "Find entities.", Empty, door, "read"),
                  Tool("lock.open", "Unlock a door.", Empty, unlock, "write", target_source="context")]
    widened = []

    def wide() -> pipeline.Runtime:
        widened.append(True)
        registry = Registry(full_tools)
        return pipeline.Runtime(registry=registry, executor=Executor(registry, MemoryLedger(),
                                                                     Approvals(b"fixture")), budget=Budget())

    registry = Registry(narrow_tools)
    runtime = pipeline.Runtime(registry=registry, executor=Executor(registry, MemoryLedger(), Approvals(b"fixture")),
                               budget=Budget(), rounds=3, widen_tools=wide)
    return runtime, calls, widened


def scripted(first_call: str, *, stream: bool = False):
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = _json.loads(request.content)
        seen.append(body)
        answered = any(message.get("role") == "tool" for message in body["messages"])
        if body.get("stream"):
            text = streamed_text("The window is closed.") if answered else streamed_tool_call(first_call, {})
            return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=text_reply("The window is closed.") if answered else tool_call(first_call, {}))

    return respond, seen


def tool_results(seen) -> list[dict]:
    return [_json.loads(message["content"]) for message in seen[-1]["messages"] if message.get("role") == "tool"]


def run_turn(runtime, respond, *, ctx=None, rounds: int = 3, stream: bool = False, trace=None):
    """Run one tool turn against a scripted model; the reply as one string."""
    trace = trace if trace is not None else Trace()

    async def go() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            options = dict(client=client, settings=loop_settings(rounds=rounds),
                           messages=[{"role": "user", "content": "x"}], runtime=runtime,
                           context=ctx or context(), trace=trace)
            if stream:
                return "".join([part async for part in pipeline.stream_tool_turn(**options)])
            return await pipeline.answer_tool_turn(**options)

    return asyncio.run(go())


def test_a_call_to_a_tool_the_caller_has_but_was_not_offered_runs_in_the_same_round():
    runtime, calls, widened = loop_runtime()
    respond, seen = scripted("ha.find")
    trace = Trace()
    assert run_turn(runtime, respond, trace=trace) == "The window is closed."
    assert calls == ["door"] and widened == [True]
    assert tool_results(seen)[0]["status"] == "read"
    assert trace.outcomes("tool_widened") == ["unknown_tool"]
    assert len(seen) == 2


def test_a_widened_unknown_write_still_passes_through_every_gate():
    runtime, calls, widened = loop_runtime()
    respond, seen = scripted("lock.open", stream=True)
    run_turn(runtime, respond, ctx=context("anonymous", writes=False), stream=True)
    assert widened == [True]
    assert calls == []
    assert tool_results(seen)[0]["status"] == "denied"


def test_a_name_the_caller_may_not_use_stays_unknown():
    runtime, calls, widened = loop_runtime()
    respond, seen = scripted("mail.delete_everything")
    trace = Trace()
    run_turn(runtime, respond, trace=trace)
    assert tool_results(seen)[0]["reason"] == "unknown_tool"
    assert trace.outcomes("tool_widened") == []


@pytest.mark.parametrize("text", [
    "I couldn't finish that with the tools I have. Could you say it another way?",
    "I don't have a tool for the windows.",
    "Sorry, I can't check the window sensors.",
    "I'm not able to control the TV.",
    "That isn't something I can check.",
])
def test_claims_of_a_missing_tool_are_recognised(text):
    assert pipeline.claims_missing_tool(text)


@pytest.mark.parametrize("text", [
    "No windows are open.",
    "I can't see any open windows.",
    "I can't check it right now, Home Assistant is not answering.",
    "Kids room window is open.",
])
def test_ordinary_answers_are_not_claims(text):
    assert not pipeline.claims_missing_tool(text)


@pytest.mark.parametrize("stream", [False, True])
def test_a_claim_on_the_last_round_widens_for_one_rescue_round(stream):
    runtime, calls, widened = loop_runtime()
    runtime = pipeline.Runtime(registry=runtime.registry, executor=runtime.executor, budget=Budget(), rounds=1,
                               widen_tools=runtime.widen_tools)
    replies = iter(["I don't have a tool for that.", "The window is closed."])
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = _json.loads(request.content)
        seen.append(body)
        reply = next(replies)
        if body.get("stream"):
            return httpx.Response(200, text=streamed_text(reply), headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=text_reply(reply))

    trace = Trace()
    assert run_turn(runtime, respond, rounds=1, trace=trace, stream=stream) == "The window is closed."
    assert widened == [True] and len(seen) == 2
    assert trace.outcomes("tool_widened") == ["ok"]


def test_a_rescue_round_that_still_claims_is_answered_not_widened_again():
    runtime, calls, widened = loop_runtime()
    runtime = pipeline.Runtime(registry=runtime.registry, executor=runtime.executor, budget=Budget(), rounds=1,
                               widen_tools=runtime.widen_tools)

    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=text_reply("I don't have a tool for that."))

    assert run_turn(runtime, respond, rounds=1) == "I don't have a tool for that."
    assert widened == [True] and len(seen) == 2


# Rounds: a probable speaker reads the house with the normal rounds (turns 2060, 2008, 2101, 2062).

def test_a_probable_speaker_gets_the_normal_rounds_and_an_unknown_voice_three():
    turn = Turn(text="Are any, uh, are any windows open?", satellite_id="assist_satellite.living_room")
    turn._principal = Principal("hugo", "probable", "speaker_id", kind="adult", shared=True)
    preferences = ConversationSettings()
    assert conversation.tool_rounds(turn, 8, preferences) == 8
    household = turn.model_copy()
    household._principal = Principal(None, "household", "satellite", shared=True)
    assert preferences.voice_unidentified_tool_rounds == 3
    assert conversation.tool_rounds(household, 8, preferences) == 3
    # A probable voice is still no basis for subagents or long research.
    assert conversation.unidentified_voice(turn)
