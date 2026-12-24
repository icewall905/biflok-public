"""The chat assistant brings in specialist agents: consulting one, and handing a turn over."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from test_hive_prompts import database, requires_database  # noqa: F401 - the module's migrated database

from biflok import conversation, hold, llm, orchestration, pipeline
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.hive import seeds
from biflok.identity import Principal
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry, Tool, ToolArguments, ToolOutput

KITCHEN = orchestration.Specialist("kitchen", "Kitchen", "Food and stock.", "You are Kitchen. KITCHEN-PROMPT",
                                   grants=("pantry.*",))
SAY = "Let me ask Kitchen what we could cook tonight."


def call(name, **arguments):
    return llm.ToolCall(id=name, function=llm.Function(name=name, arguments=json.dumps(arguments)))


HAND_OFF = call(orchestration.HAND_OFF, agent="kitchen", request="Dinner from the fridge", say=SAY)
CONSULT = call(orchestration.CONSULT, agent="Kitchen", question="What is in the fridge?")


@pytest.fixture
def house(monkeypatch):
    """A turn whose caller may use a pantry read, a pantry write and an unrelated mailbox."""
    ran, offered = [], []

    def tool(name, access="read"):
        async def handler(arguments):
            ran.append(name)
            return ToolOutput({"items": ["eggs"]}, verified=True)
        return Tool(name, name, ToolArguments, handler, access,
                    target_source="context" if access == "write" else "argument")

    def runtime_for(state, turn, *, allow=None, orchestra=None, delegation=None, **options):
        tools = [tool("pantry.stock"), tool("pantry.add", "write"), tool("mail.search"), tool("light", "write")]
        tools = [item for item in tools if allow is None or allow(item)]
        if orchestra is not None:
            tools.extend(orchestra.tools())
        registry = Registry(tools)
        return pipeline.Runtime(registry, Executor(registry, MemoryLedger(), Approvals(b"fixture")), Budget())

    state = SimpleNamespace(client=None, db=None, settings=Settings(
        api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"), tools_enabled=True))
    monkeypatch.setattr(pipeline, "runtime_for", runtime_for)
    monkeypatch.setattr(pipeline, "turn_context", lambda state, turn: Context(
        turn.turn_id, Actor("parent", "adult"), allow_writes=True))

    def run(main, specialist, *, stream, satellite=None, announce=None):
        async def decide(messages, tools):
            names = [item["function"]["name"] for item in tools]
            special = "KITCHEN-PROMPT" in messages[0]["content"]
            offered.append(("kitchen" if special else "main", names, [dict(item) for item in messages]))
            done = [item for item in messages if item["role"] == "tool"]
            return (specialist if special else main)(done)

        async def answer_with_tools(client, settings, messages, tools, record, **kwargs):
            said = await decide(messages, tools)
            return llm.ToolCompletion(text=said) if isinstance(said, str) else llm.ToolCompletion(text="", tool_calls=said)

        async def stream_answer_tools(client, settings, messages, tools, record, **kwargs):
            said = await decide(messages, tools)
            yield ("text" if isinstance(said, str) else "tools"), said

        monkeypatch.setattr(pipeline, "answer_with_tools", answer_with_tools)
        monkeypatch.setattr(pipeline, "stream_answer_tools", stream_answer_tools)

        async def go():
            turn = conversation.Turn(text="What can we cook?", satellite_id=satellite)
            turn._principal = Principal("parent", "verified", "console", (), "adult")
            trace = conversation.TurnTrace()
            messages = [{"role": "system", "content": "House rules."}, {"role": "user", "content": turn.text}]
            runtime = conversation.tools_for_turn(state, turn, turn, trace, None, messages, 30, None, None,
                                                  (KITCHEN,), announce)
            common = {"client": None, "settings": state.settings, "messages": messages, "runtime": runtime,
                      "context": pipeline.turn_context(state, turn), "trace": trace}
            if stream:
                return [part async for part in pipeline.stream_tool_turn(**common)]
            return await pipeline.answer_tool_turn(**common)

        return asyncio.run(go())

    return SimpleNamespace(run=run, ran=ran, offered=offered)


def cook(done):
    return "Make an omelette." if done else [call("pantry.stock")]


def test_a_streamed_hand_off_tells_the_person_then_the_specialist_answers(house):
    parts = house.run(lambda done: [HAND_OFF], cook, stream=True)
    assert parts == [pipeline.Progress(SAY, hold=True), "Kitchen: Make an omelette."]
    assert house.ran == ["pantry.stock"]
    # The main model is not asked again, and the specialist cannot pass the turn on.
    assert [who for who, *_ in house.offered] == ["main", "kitchen", "kitchen"]
    _, tools, messages = house.offered[1]
    assert tools == ["pantry.stock", "pantry.add"]
    assert messages[0]["content"].startswith("House rules.")
    assert orchestration.GUIDANCE not in messages[0]["content"]
    assert messages[-1]["content"].startswith("What can we cook?")
    assert "Dinner from the fridge" in messages[-1]["content"]


def test_a_room_hears_the_hand_off_without_a_written_label(house):
    assert house.run(lambda done: [HAND_OFF], cook, stream=True, satellite="assist_satellite.office") == [
        pipeline.Progress(SAY, hold=True), "Make an omelette."]


def test_a_whole_reply_announces_the_hand_off_or_opens_with_it(house):
    told = []

    async def announce(text):
        told.append(text)

    assert house.run(lambda done: [HAND_OFF], cook, stream=False, announce=announce) == "Kitchen: Make an omelette."
    assert told == [SAY]
    assert house.run(lambda done: [HAND_OFF], cook, stream=False) == f"{SAY}\n\nKitchen: Make an omelette."


@pytest.mark.parametrize("stream", [True, False])
def test_a_consulted_specialist_only_reads_and_the_assistant_answers(house, stream):
    def main(done):
        if not done:
            return [CONSULT]
        assert json.loads(done[-1]["content"])["data"] == {"agent": "Kitchen", "report": "Make an omelette."}
        return "Kitchen suggests an omelette."

    said = house.run(main, cook, stream=stream)
    assert "".join(said) == "Kitchen suggests an omelette."
    assert house.offered[1][1] == ["pantry.stock"]


def test_a_turn_that_changed_something_is_not_handed_over(house):
    def main(done):
        if not done:
            # Made beside another call, the hand-off waits for that call's result.
            return [call("light"), HAND_OFF]
        if len(done) == 1:
            return [HAND_OFF]
        assert json.loads(done[-1]["content"])["data"]["handed_off"] is False
        return "The light is on."

    assert house.run(main, cook, stream=True) == ["The light is on."]
    assert house.ran == ["light"]


def test_an_unknown_specialist_is_reported_to_the_assistant(house):
    def main(done):
        if not done:
            return [call(orchestration.HAND_OFF, agent="gardener", request="Roses", say="Asking.")]
        assert json.loads(done[-1]["content"])["data"]["specialists"] == ["kitchen"]
        return "I can help with that myself."

    assert house.run(main, cook, stream=True) == ["I can help with that myself."]


def test_a_specialist_none_of_whose_tools_the_caller_may_use_is_unavailable(house, monkeypatch):
    monkeypatch.setitem(globals(), "KITCHEN", orchestration.Specialist(
        "kitchen", "Kitchen", "Food.", "KITCHEN-PROMPT", grants=("syndex.*",)))

    def main(done):
        if not done:
            return [HAND_OFF]
        assert json.loads(done[-1]["content"])["data"]["available"] is False
        return "Nobody can check that here."

    assert house.run(main, cook, stream=True) == ["Nobody can check that here."]


def test_the_hand_off_line_replaces_a_generated_hold_update():
    async def scenario():
        async def parts():
            yield pipeline.Progress(SAY, hold=True)
            await asyncio.sleep(.03)
            yield "Omelette."

        async def make_hold():
            raise AssertionError("no update was due")

        activity = hold.Activity(request="x")
        items = [item async for item in conversation.held_parts(
            parts(), hold_after=.02, make_hold=make_hold, activity=activity, deadline_seconds=5)]
        assert items == [pipeline.Progress(SAY, hold=True), "Omelette."]
        assert activity.spoken == [SAY]

    asyncio.run(scenario())


@pytest.mark.parametrize(("satellite", "trust", "unsure", "offered"), [
    (None, "verified", True, True),
    ("assist_satellite.office", "recognized", False, True),
    ("assist_satellite.office", "recognized", True, False),
    ("assist_satellite.office", "household", False, False),
])
def test_only_a_turn_meant_for_us_brings_in_specialists(monkeypatch, satellite, trust, unsure, offered):
    async def load(state, principal):
        return (KITCHEN,)

    monkeypatch.setattr(orchestration, "load", load)
    monkeypatch.setattr(conversation, "unsure_route", lambda trace: unsure)
    turn = conversation.Turn(text="Dinner?", satellite_id=satellite)
    turn._principal = Principal("parent", trust, "voice", (), "adult")
    state = SimpleNamespace(settings=SimpleNamespace(tools_enabled=True))
    found = asyncio.run(conversation.specialists_for(state, turn, conversation.TurnTrace()))
    assert bool(found) is offered


def test_quick_research_is_answered_in_the_conversation():
    messages = [{"role": "user", "content": "x"}]
    assert not conversation.add_research_report_guidance(messages, "Do some quick research on heat pumps")
    assert conversation.add_research_report_guidance(messages, "Research heat pumps")


@requires_database
def test_the_caller_reaches_household_agents_and_their_own(database):  # noqa: F811
    async def scenario():
        await seeds.seed_agents(database)
        async with database.begin() as connection:
            for key in ("ann", "ben"):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind) VALUES (:key, :key, 'adult')
                """), {"key": key})
                await connection.execute(text("""
                    INSERT INTO bees (id, name, role, kind, mascot, accent, description, prompt, tool_grants,
                                      owner_person, enabled)
                    SELECT :id, :id, role, 'custom', mascot, accent, 'Garden help', 'Prompt', '{web_search}',
                           :key, true
                    FROM bees WHERE id = 'kitchen'
                """), {"id": f"garden-{key}", "key": key})
        state = SimpleNamespace(db=database)
        ann = await orchestration.load(state, Principal("ann", "verified", "console", (), "adult"))
        shared = await orchestration.load(state, Principal("ann", "verified", "matrix", (), "adult", True))
        ids = {item.id for item in ann}
        assert {"kitchen", "scout", "garden-ann"} <= ids
        assert not ids & {"garden-ben", *orchestration.NOT_SPECIALISTS}
        assert "garden-ann" not in {item.id for item in shared}
        kitchen = next(item for item in ann if item.id == "kitchen")
        assert "pantry.*" in kitchen.grants and "Recipes" in kitchen.about

    asyncio.run(scenario())


def test_the_real_tool_list_is_narrowed_by_the_grants_and_carries_the_roster():
    state = SimpleNamespace(
        settings=Settings(api_key="fixture", primary=Backend(url="https://fixture.test", model="fixture"),
                          web_search_url="https://search.test", tools_enabled=True),
        db=None, bridge=BridgeCache(), client=None, configured_tools=[], approvals=Approvals(b"fixture"),
        secret_box=None,
    )
    turn = conversation.Turn(text="What can we cook tonight?", user_id="allowed")
    scout = orchestration.Specialist("scout", "Researcher", "Finds things out.", "SCOUT-PROMPT",
                                     grants=("web_search", "web.fetch"))
    messages = [{"role": "system", "content": "House rules."}, {"role": "user", "content": turn.text}]
    runtime = conversation.tools_for_turn(state, turn, turn, conversation.TurnTrace(), None, messages, 30, None,
                                          None, (scout,))
    # Offered whatever the words of the request, since its keywords cannot name every specialty.
    assert {orchestration.CONSULT, orchestration.HAND_OFF} <= set(runtime.registry.tools)
    assert "scout (Researcher)" in runtime.registry.tools[orchestration.HAND_OFF].description
    opened = runtime.orchestra.open_agent(scout, "Easy dinners", False)
    assert set(opened.runtime.registry.tools) == {"web_search", "web.fetch"}
