"""Unit tests for the generated ``hive.*`` tools and the persona automation index."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError

from biflok.conversation import Turn, TurnTrace
from biflok.hive import actions
from biflok.hive.context import CallContext
from biflok.identity import Principal
from biflok.tools import hive as hive_tools_mod
from biflok.tools.execution import Budget, Executor
from biflok.tools.hive import (
    automation_index,
    automation_turn,
    hive_tools,
    schedule_words,
)
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry, Tool, ToolArguments, ToolOutput

EXPECTED_TOOL_IDS = {
    "hive.overview",
    "hive.automation.list", "hive.automation.get", "hive.automation.history",
    "hive.automation.create", "hive.automation.update", "hive.automation.dry_run",
    "hive.automation.run_now", "hive.automation.pause", "hive.automation.resume",
    "hive.automation.revert", "hive.automation.delete",
    "hive.run.get",
    "hive.digest.list",
    "hive.bee.list", "hive.bee.get", "hive.bee.history", "hive.bee.create",
    "hive.bee.update", "hive.bee.revert", "hive.bee.try", "hive.bee.reset",
    "hive.prompt.list", "hive.prompt.get", "hive.prompt.set", "hive.prompt.reset",
    "hive.tools.catalog",
    "hive.pack.list", "hive.pack.get", "hive.pack.update", "hive.role.list",
    "probe.test", "probe.kinds",
    "board.forums", "board.list", "board.read", "board.post", "board.reply", "board.react", "board.hide",
    "board.moderate", "board.delete", "board.watch", "board.forum.create", "board.forum.update",
    "board.mark_read", "board.search", "board.edit", "board.members", "board.inbox",
    "board.conversation", "board.message", "board.conversation.leave",
    "board.forum.delete",
    "research.start", "research.status", "research.get", "research.list",
    "research.cancel", "research.delete",
    "pet.list", "pet.get", "pet.create", "pet.update",
    "pet.self.history", "pet.self.diff", "pet.freeze",
    "pet.self.revert", "pet.self.reset", "pet.self.edit",
    "team.list", "team.get", "team.create", "team.update", "team.delete",
    "team.revert", "team.start", "team.run.get", "team.cancel",
    "mailtriage.overview", "mailtriage.items", "mailtriage.correct", "mailtriage.rerun",
    "hive.health.overview", "hive.health.routines.list", "hive.health.facts.list",
    "hive.health.knowledge.search", "hive.health.day", "hive.health.trend",
    "hive.health.board", "hive.health.routine.run", "hive.health.routine.set",
    "hive.health.fact.add", "hive.health.plan_week",
}
EXPECTED_WRITE_TOOLS = {
    "hive.automation.create", "hive.automation.update", "hive.automation.dry_run",
    "hive.automation.run_now", "hive.automation.pause", "hive.automation.resume",
    "hive.automation.revert", "hive.automation.delete",
    "hive.bee.create", "hive.bee.update", "hive.bee.revert", "hive.bee.reset",
    "hive.prompt.set", "hive.prompt.reset",
    "hive.pack.update",
    "board.post", "board.reply", "board.react", "board.hide", "board.moderate",
    "board.delete", "board.watch", "board.forum.create", "board.forum.update", "board.forum.delete",
    "board.mark_read", "board.edit", "board.message", "board.conversation.leave",
    "research.start", "research.cancel", "research.delete",
    "pet.create", "pet.update",
    "pet.freeze", "pet.self.revert", "pet.self.reset", "pet.self.edit",
    "team.create", "team.update", "team.delete", "team.revert", "team.start",
    "team.cancel",
    "mailtriage.correct", "mailtriage.rerun",
    "hive.health.routine.run", "hive.health.routine.set", "hive.health.fact.add",
    "hive.health.plan_week",
}


def state(*, db=None, configured_tools=(), dispatcher=None) -> SimpleNamespace:
    return SimpleNamespace(
        db=db,
        configured_tools=list(configured_tools),
        runner_dispatcher=dispatcher,
        client=None,
        settings=None,
    )


def turn(text: str = "hello", *, person: str = "alice", trust: str = "verified",
         kind: str = "adult", persona: str = "biflok", shared: bool = False) -> Turn:
    value = Turn(text=text, assistant_id="biflok")
    value._principal = Principal(person, trust, "console_user", (), kind, shared)
    value._persona = persona
    return value


def tool_map(*, configured_tools=(), dispatcher=None) -> dict[str, Tool]:
    return {
        tool.id: tool for tool in hive_tools(
            state(configured_tools=configured_tools, dispatcher=dispatcher), turn(),
            owner="alice", channel="chat",
        )
    }


def tool_payload(tool: Tool, values: dict) -> dict:
    arguments = tool.arguments.model_validate(values)
    return hive_tools_mod._automation_payload(tool.id, arguments)


# ---------------------------------------------------------------------------
# Registry shape, schemas and argument adaptation.
# ---------------------------------------------------------------------------


def test_tool_ids_and_access_match_the_action_registry():
    tools = tool_map()
    assert set(tools) == EXPECTED_TOOL_IDS == set(actions.ACTIONS)
    assert {tool.id for tool in tools.values() if tool.access == "write"} == EXPECTED_WRITE_TOOLS
    for action in actions.list_actions():
        tool = tools[action.name]
        assert tool.access == action.access
        assert tool.description == action.description
        assert tool.roles == frozenset({"adult", "child"})
        assert tool.target_source == "context"
        assert tool.confirmation is False
        assert tool.id != "hive.write"
    Registry(tools.values())  # validates write targets and duplicate ids


def test_write_verbs_require_a_reason_and_automation_get_accepts_slug_or_id():
    tools = tool_map()
    for name in EXPECTED_WRITE_TOOLS:
        schema = tools[name].arguments.model_json_schema()
        assert "reason" in schema.get("required", []), name
        with pytest.raises(ValidationError):
            tools[name].arguments.model_validate({"patch": {}, "base_rev": 1})

    get = tools["hive.automation.get"]
    assert {"slug", "id", "ref"} <= set(get.arguments.model_fields)
    assert get.arguments.model_validate({"slug": "daily-auto-search"}).slug == "daily-auto-search"
    assert get.arguments.model_validate({"id": 4}).id == 4
    assert tool_payload(get, {"slug": "daily-auto-search"}) == {"ref": "daily-auto-search"}
    assert tool_payload(get, {"id": 4}) == {"ref": "4"}

    history = tools["hive.automation.history"]
    assert {"slug", "id", "ref"} <= set(history.arguments.model_fields)
    assert tool_payload(history, {"slug": "daily-auto-search"}) == {"ref": "daily-auto-search"}

    update = tools["hive.automation.update"]
    assert "slug" in update.arguments.model_fields
    payload = tool_payload(update, {
        "slug": "daily-auto-search", "base_rev": 4,
        "patch": {"instruction": "also search bilbasen.dk"}, "reason": "Owner asked",
    })
    assert payload == {
        "ref": "daily-auto-search", "base_rev": 4,
        "patch": {"instruction": "also search bilbasen.dk"}, "reason": "Owner asked",
    }
    dry_run = tools["hive.automation.dry_run"]
    assert tool_payload(dry_run, {
        "id": 4, "patch": {"condition": "change"}, "reason": "Preview",
    }) == {"ref": "4", "patch": {"condition": "change"}, "reason": "Preview"}


def test_required_fields_align_with_action_models():
    tools = tool_map()
    required = {
        "hive.automation.update": {"base_rev", "reason"},
        "hive.automation.create": {"reason"},
        "hive.automation.dry_run": {"reason"},
        "hive.automation.revert": {"to_rev", "reason"},
        "hive.automation.run_now": {"reason"},
        "hive.bee.get": {"id"},
        "hive.bee.history": {"id"},
        "hive.bee.update": {"id", "base_rev", "reason"},
        "hive.bee.revert": {"id", "reason"},
        "hive.prompt.get": {"key"},
        "hive.prompt.set": {"key", "body", "base_rev", "reason"},
        "hive.prompt.reset": {"key", "base_rev", "reason"},
        "hive.run.get": {"id"},
        "pet.get": {"id"},
        "pet.update": {"id", "base_rev", "reason"},
        "pet.self.diff": {"id", "from_rev", "to_rev"},
        "pet.freeze": {"id", "frozen", "reason"},
        "pet.self.revert": {"id", "to_rev", "reason"},
        "pet.self.reset": {"id", "reason"},
        "pet.self.edit": {"id", "base_rev", "reason"},
    }
    for name, fields in required.items():
        schema = tools[name].arguments.model_json_schema()
        assert fields <= set(schema.get("required", [])), name


def test_conflicting_identifiers_are_refused_before_the_action():
    get = tool_map()["hive.automation.get"]
    arguments = get.arguments.model_validate({"slug": "daily-auto-search", "id": 4})
    with pytest.raises(actions.ActionError) as error:
        hive_tools_mod._automation_payload(get.id, arguments)
    assert error.value.code == "invalid"
    update = tool_map()["hive.automation.update"]
    with pytest.raises(actions.ActionError) as error:
        hive_tools_mod._automation_payload(
            update.id,
            update.arguments.model_validate({"base_rev": 1, "reason": "Missing ref"}),
        )
    assert error.value.code == "invalid"


def test_catalog_lists_configured_and_hive_tools():
    class Empty(ToolArguments):
        pass

    async def noop(_: Empty) -> ToolOutput:
        return ToolOutput({"ok": True})

    fixture = Tool("fixture.read", "A configured fixture tool", Empty, noop, "read")
    catalog = tool_map(configured_tools=[fixture])["hive.tools.catalog"]
    arguments = catalog.arguments.model_validate({})
    output = asyncio.run(catalog.handler(arguments))
    ids = {entry["id"] for entry in output.data["tools"]}
    assert {"fixture.read", "hive.tools.catalog", "hive.automation.get"} <= ids
    entry = next(item for item in output.data["tools"] if item["id"] == "hive.automation.update")
    assert entry["access"] == "write"
    assert "base_rev" in tool_map()["hive.automation.update"].arguments.model_fields


# ---------------------------------------------------------------------------
# Context building and error translation.
# ---------------------------------------------------------------------------


def test_handler_builds_chat_context_and_normalizes_slug():
    captured: list[tuple[str, dict, CallContext]] = []

    async def fake_call(name, arguments, context):
        captured.append((name, arguments, context))
        return {"id": 4, "rev": 4, "slug": "daily-auto-search"}

    dispatcher = object()
    tools = tool_map(dispatcher=dispatcher)
    get = tools["hive.automation.get"]
    arguments = get.arguments.model_validate({"slug": "daily-auto-search"})
    with patch.object(hive_tools_mod.actions, "call", new=AsyncMock(side_effect=fake_call)):
        output = asyncio.run(get.handler(arguments))

    assert output.data == {"id": 4, "rev": 4, "slug": "daily-auto-search"}
    name, payload, context = captured[0]
    assert (name, payload) == ("hive.automation.get", {"ref": "daily-auto-search"})
    assert context.person_key == "alice"
    assert context.via == "chat"
    assert (context.author_kind, context.author_ref) == ("bee", "biflok")
    assert context.extra["chat_persona"] is True
    assert context.extra["dispatcher"] is dispatcher
    assert context.tool_registry is not None
    assert "hive.automation.get" in context.tool_registry.tools


def test_action_error_becomes_model_visible_data():
    update = tool_map()["hive.automation.update"]
    arguments = update.arguments.model_validate({
        "slug": "daily-auto-search", "base_rev": 4, "patch": {"title": "x"},
        "reason": "Owner asked",
    })
    with patch.object(
        hive_tools_mod.actions, "call",
        new=AsyncMock(side_effect=actions.ActionError("forbidden", "You can only edit your own automations")),
    ):
        output = asyncio.run(update.handler(arguments))
    assert output.verified is False
    assert output.data["ok"] is False
    assert output.data["outcome"] == "forbidden"
    assert output.data["error"] == {
        "code": "forbidden", "message": "You can only edit your own automations",
    }


def test_validation_errors_and_missing_reason_are_reported_not_raised():
    tools = Registry(tool_map().values())
    executor = Executor(tools, MemoryLedger(), Approvals(b"fixture-key"))
    context = Context(uuid4(), Actor("alice", "adult"), allow_writes=True)
    update = asyncio.run(executor.invoke(
        "hive.automation.update",
        {"slug": "daily-auto-search", "base_rev": 4, "patch": {}},
        context, Budget(),
    ))
    assert (update.status, update.reason) == ("denied", "invalid_arguments")
    assert "reason" in (update.message or "")


def test_conflict_payload_is_returned_as_tool_result_data():
    conflict = {
        "conflict": True, "id": 4, "rev": 5,
        "updated_by": {"author_kind": "bee", "author_ref": "biflok", "via": "chat", "rev": 5},
    }
    tools = Registry(tool_map().values())
    executor = Executor(tools, MemoryLedger(), Approvals(b"fixture-key"))
    context = Context(uuid4(), Actor("alice", "adult"), allow_writes=True)
    arguments = {
        "slug": "daily-auto-search", "base_rev": 4, "patch": {"title": "Stale"},
        "reason": "Stale edit",
    }
    with patch.object(hive_tools_mod.actions, "call", new=AsyncMock(return_value=conflict)):
        decision = asyncio.run(executor.invoke(
            "hive.automation.update", arguments, context, Budget(),
        ))
    assert decision.status == "unverified"
    assert decision.data == conflict


# ---------------------------------------------------------------------------
# Persona automation index.
# ---------------------------------------------------------------------------


def row(slug: str, *, person: str = "alice", title: str | None = None, bee: str = "Scout",
        trigger: dict | None = None, result: str = "2 new", status: str = "active") -> dict:
    return {
        "slug": slug, "title": title or slug.replace("-", " ").title(),
        "bee_id": bee.lower(), "bee_name": bee,
        "trigger": trigger or {"type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"},
        "last_result": result, "status": status, "person_key": person,
    }


def test_automation_turn_gate_uses_route_or_words():
    assert automation_turn("add Bilbasen to my daily auto-search")
    assert automation_turn("change my daily search automation")
    assert automation_turn("show me the hive")
    assert automation_turn("hello", "organize")
    assert automation_turn("hello", "research")
    assert not automation_turn("what's the weather")
    assert not automation_turn("hello", "generalist")
    assert not automation_turn("hello", None)


def test_schedule_words_are_human_readable():
    assert schedule_words({
        "type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        "timezone": "Europe/Copenhagen",
    }) == "every day 09:00"
    assert schedule_words({"type": "manual"}) == "manual"
    assert schedule_words({"type": "webhook"}) == "webhook"
    assert schedule_words('{"type": "schedule", "rrule": "FREQ=WEEKLY;BYDAY=MO;BYHOUR=8;BYMINUTE=30"}') \
        == "every Monday 08:30"


def test_index_is_compact_and_capped_at_twenty_lines():
    assert automation_index([]) == ""
    text = automation_index([row("daily-auto-search")], person_key="alice")
    assert text == (
        "Your automations:\n"
        "- daily-auto-search · Daily Auto Search · Scout · every day 09:00 · last: 2 new"
    )
    many = automation_index([row(f"auto-{index}") for index in range(30)], person_key="alice")
    lines = many.splitlines()
    assert lines[0] == "Your automations:"
    assert len(lines) <= 20
    assert lines[-1] == "- … and 12 more (use hive.automation.list to search)"
    assert automation_index([row("only")], limit_lines=1) == "Your automations:"


def test_index_puts_the_owner_first_and_redacts_and_truncates():
    rows = [
        row("theirs", person="bob"),
        row("mine", person="alice"),
        row("paused", person="alice", status="paused"),
    ]
    lines = automation_index(rows, person_key="alice").splitlines()
    assert lines[1].startswith("- mine ")
    assert lines[2].startswith("- paused ")
    assert lines[3].startswith("- theirs ")

    secret = "token " + "sk-" + "a" * 30 + " and " + "x" * 200
    rendered = automation_index([row("secret", result=secret)], person_key="alice")
    assert "sk-" not in rendered
    assert "[redacted]" in rendered
    assert "…" in rendered
    assert all(len(line) < 420 for line in rendered.splitlines())


def test_headless_hive_tool_context_is_not_a_chat_persona():
    captured = []

    async def fake_call(name, arguments, context):
        captured.append(context)
        return {"ok": True}

    for channel in (None, "chat"):
        state = SimpleNamespace(db=None, configured_tools=[], client=None, settings=None)
        tools = {tool.id: tool for tool in hive_tools(state, turn(), owner="alice", channel=channel)}
        tool = tools["hive.automation.update"]
        arguments = tool.arguments.model_validate({
            "slug": "daily-auto-search", "base_rev": 4, "patch": {}, "reason": "Owner asked",
        })
        with patch.object(hive_tools_mod.actions, "call", new=AsyncMock(side_effect=fake_call)):
            asyncio.run(tool.handler(arguments))
    assert "chat_persona" not in captured[0].extra
    assert captured[1].extra["chat_persona"] is True


def test_chat_write_counter_caps_a_turn_without_a_saved_trace_row():
    from biflok.hive import actions as hive_actions
    from biflok.hive.runner import HiveSettings

    async def scenario():
        counter = {"count": 0}
        context = CallContext.for_person("alice", is_admin=True, via="chat", author_kind="bee",
                                         author_ref="biflok")
        context.extra["write_unit_counter"] = counter
        with patch.object(hive_actions, "_hive_settings", new=AsyncMock(return_value=HiveSettings())):
            for _ in range(5):
                await hive_actions._before_definition_write(None, context, "Owner asked")
            assert counter["count"] == 5
            with pytest.raises(hive_actions.ActionError) as error:
                await hive_actions._before_definition_write(None, context, "Sixth change")
        assert error.value.code == "write_cap"

    asyncio.run(scenario())


def test_dry_run_execute_once_uses_only_read_only_tools_and_a_chat_timeout():
    from biflok.hive import actions as hive_actions
    from biflok.hive.schema import AutomationDef

    definition = AutomationDef.model_validate({
        "slug": "daily-auto-search", "person_key": "alice", "title": "Daily auto-search",
        "kind": "watch", "bee_id": "scout", "instruction": "Check bilbasen.dk",
        "tools": ["web_search", "web.fetch"],
        "trigger": {"type": "manual"},
        "delivery": {"mode": "notify", "channels": None, "quiet_hours": True},
    })
    context = CallContext.for_person("alice", is_admin=True, via="chat")
    state = SimpleNamespace(db=None, settings=None, client=None)
    captured = {}

    async def fake_run_instruction(state_arg, person_key, instruction, tool_ids, **kwargs):
        captured.update({"person": person_key, "instruction": instruction,
                         "tool_ids": list(tool_ids), "kwargs": kwargs})
        return {"ok": True}

    with patch("biflok.hive.runner.run_instruction", new=AsyncMock(side_effect=fake_run_instruction)):
        asyncio.run(hive_actions.execute_once_hook(
            definition, definition.instruction, ["web_search", "web.fetch"],
            replace(context, extra={**context.extra, "state": state}),
        ))
    assert captured["tool_ids"] == ["web_search", "web.fetch"]
    assert captured["kwargs"]["bee"]["tool_grants"] == ["web_search", "web.fetch"]
    assert captured["kwargs"]["automation_tools"] == ["web_search", "web.fetch"]
    tool = tool_map()["hive.automation.update"]
    assert tool.timeout == 60.0


@pytest.mark.parametrize("tool_name", ["hive.automation.update", "board.react", "team.update"])
def test_a_refused_hive_write_is_fed_back_to_the_model_not_uncertain(tool_name):
    from biflok import pipeline
    from biflok.llm import Function, ToolCall
    from biflok.tools.execution import Budget, Context, Decision
    from biflok.tools.policy import Actor

    class RefusingExecutor:
        async def invoke(self, name, values, context, budget):
            return Decision(status="unverified", tool=name, verified=False, data={
                "ok": False, "outcome": "forbidden",
                "error": {"code": "forbidden", "message": "You can only edit your own automations"},
                "message": "You can only edit your own automations",
            })

    call = ToolCall(id="c1", function=Function(name=tool_name, arguments="{}"))
    trace = TurnTrace()
    results, outcome = asyncio.run(pipeline.execute(
        [call], executor=RefusingExecutor(),
        context=Context(uuid4(), Actor("alice", "adult"), allow_writes=True),
        budget=Budget(), trace=trace,
    ))
    assert outcome == "failed"
    assert "forbidden" in results[0]["content"]


def test_two_registries_for_one_turn_share_the_hive_write_counter():
    from biflok.hive import actions as hive_actions

    captured = []
    shared_turn = turn()

    async def fake_call(name, arguments, context):
        captured.append(context)
        return {"ok": True}

    state = SimpleNamespace(db=None, configured_tools=[], client=None, settings=None)
    first = {tool.id: tool for tool in hive_tools(state, shared_turn, owner="alice", channel="chat")}
    second = {tool.id: tool for tool in hive_tools(state, shared_turn, owner="alice", channel="chat")}
    arguments = {
        "slug": "daily-auto-search", "base_rev": 4, "patch": {}, "reason": "Owner asked",
    }
    with patch.object(hive_tools_mod.actions, "call", new=AsyncMock(side_effect=fake_call)):
        asyncio.run(first["hive.automation.update"].handler(
            first["hive.automation.update"].arguments.model_validate(arguments)))
        asyncio.run(second["hive.automation.update"].handler(
            second["hive.automation.update"].arguments.model_validate(arguments)))
    assert captured[0].extra["write_unit_counter"] is captured[1].extra["write_unit_counter"]
    assert captured[0].extra["write_unit_counter"]["started_at"]
    assert captured[0].extra["write_unit_counter"]["author_ref"] == "biflok"
