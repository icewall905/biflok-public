"""Tests for the Hive action registry skeleton and call context."""

import asyncio

import pytest
from pydantic import ValidationError

from biflok.hive import actions
from biflok.hive.context import CallContext


def run(coro):
    return asyncio.run(coro)


def test_registry_metadata_has_required_fields():
    for action in actions.ACTIONS.values():
        assert action.name.startswith(("hive.", "probe.", "board.", "research.", "pet.", "team.",
                                       "mailtriage."))
        assert action.access in {"read", "write"}
        assert isinstance(action.description, str) and action.description
        assert callable(action.handler)
        schema = action.args_schema()
        assert schema["type"] == "object"


def test_registry_read_verbs_present():
    names = {action.name for action in actions.list_actions()}
    assert {
        "hive.overview", "hive.bee.list", "hive.bee.get", "hive.bee.history",
        "hive.prompt.list", "hive.prompt.get", "hive.tools.catalog",
        "hive.pack.list", "hive.pack.get", "hive.role.list",
        "probe.kinds", "probe.test",
        "board.list", "board.read", "board.post", "board.reply", "board.react", "board.hide",
        "research.status", "research.get", "research.list",
        "pet.list", "pet.get",
        "team.list", "team.get", "team.run.get",
    } <= names


def test_registry_has_no_g1_verbs():
    for name in actions.ACTIONS:
        lowered = name.lower()
        for forbidden in actions.FORBIDDEN_ACTION_PARTS:
            assert forbidden not in lowered, (name, forbidden)
        assert not any(
            part in lowered
            for part in ("device", "household_alert", "speaker", "ha_block", "permissions")
        )
    allowed_prefixes = ("hive.overview", "hive.automation.", "hive.bee.", "hive.prompt.",
                        "hive.run.", "hive.digest.list", "hive.tools.catalog", "hive.pack.",
                        "hive.role.", "probe.test", "probe.kinds", "board.", "research.",
                        "pet.", "team.", "mailtriage.", "hive.health.")
    for name in actions.ACTIONS:
        assert name.startswith(allowed_prefixes), name


def test_call_validates_arguments_and_rejects_extra_fields():
    context = CallContext.for_person("fixture-person", is_admin=True)
    with pytest.raises(ValidationError):
        run(actions.call("hive.bee.get", {"id": "scout", "extra": 1}, context))
    with pytest.raises(actions.ActionError) as error:
        run(actions.call("hive.no_such_verb", {}, context))
    assert error.value.code == "unknown_action"


def test_overview_is_a_stub_shape_without_a_database():
    context = CallContext.for_person("fixture-person")
    result = run(actions.call("hive.overview", {}, context))
    assert set(result) >= {"counts", "attention", "paused"}
    assert set(result["counts"]) >= {"bees", "automations", "runs_today", "changes_today", "needs_you"}


def test_non_admin_scoping_own_automations_and_household_read_only():
    person = CallContext.for_person("alice", is_admin=False)
    admin = CallContext.for_person("root", is_admin=True)
    assert person.can_edit_automation("alice")
    assert not person.can_edit_automation("bob")
    assert admin.can_edit_automation("bob")
    assert person.can_read_household()
    assert not person.can_edit_household()
    assert admin.can_edit_household()
    assert person.can_edit_person("alice")
    assert not person.can_edit_person("bob")
    assert admin.can_edit_person("bob")


def test_unsigned_in_caller_cannot_read_household():
    anonymous = CallContext()
    assert not anonymous.can_read_household()
    with pytest.raises(actions.ActionError) as error:
        run(actions.call("hive.bee.list", {}, anonymous))
    assert error.value.code == "forbidden"


def test_bee_actions_without_engine_return_empty_shapes():
    context = CallContext.for_person("fixture-person", is_admin=True)
    assert run(actions.call("hive.bee.list", {}, context))["bees"] == []
    assert run(actions.call("hive.bee.get", {"id": "scout"}, context)) is None
    assert run(actions.call("hive.bee.history", {"id": "scout"}, context))["revisions"] == []


def test_tools_catalog_reads_registry_descriptions():
    from biflok.tools.builtin import CalculatorArguments
    from biflok.tools.registry import Registry, Tool, ToolOutput

    async def handler(arguments):
        return ToolOutput({"value": 1.0})

    tool = Tool("calculator.evaluate", "Evaluate arithmetic", CalculatorArguments, handler, "read")
    context = CallContext.for_person("fixture-person", is_admin=True,
                                     tool_registry=Registry([tool]))
    result = run(actions.call("hive.tools.catalog", {}, context))
    assert result["tools"][0] == {
        "id": "calculator.evaluate", "access": "read",
        "description": "Evaluate arithmetic", "confirmation": False,
    }
    assert [tool["id"] for tool in result["tools"]].count("calculator.evaluate") == 1


def test_tools_catalog_reads_a_plain_list_of_tools():
    """`app.state.configured_tools` is a list, and the agent API passes it straight through."""
    from biflok.tools.builtin import CalculatorArguments
    from biflok.tools.registry import Tool, ToolOutput

    async def handler(arguments):
        return ToolOutput({"value": 1.0})

    tool = Tool("calculator.evaluate", "Evaluate arithmetic", CalculatorArguments, handler, "read")
    context = CallContext.for_person("fixture-person", is_admin=True, tool_registry=[tool])
    result = run(actions.call("hive.tools.catalog", {}, context))
    assert result["tools"][0] == {
        "id": "calculator.evaluate", "access": "read",
        "description": "Evaluate arithmetic", "confirmation": False,
    }
    assert [tool["id"] for tool in result["tools"]].count("calculator.evaluate") == 1


def test_tools_catalog_lists_built_in_tools_without_a_registry():
    """The live API holds only external tools, so built-ins such as web_search must still appear
    or the console marks a bee's own grants as refused."""
    context = CallContext.for_person("fixture-person", is_admin=True, tool_registry=[])
    tools = {tool["id"]: tool for tool in run(actions.call("hive.tools.catalog", {}, context))["tools"]}
    assert tools["web_search"]["access"] == "read"
    assert tools["web.fetch"]["access"] == "read"
    assert tools["reminders.create"]["access"] == "write"


def test_prompt_actions_read_the_registry_without_a_database():
    from biflok import agent_runs

    context = CallContext.for_person("fixture-person", is_admin=True)
    listed = run(actions.call("hive.prompt.list", {}, context))
    assert listed["rev"] is None
    entries = {item["key"]: item for item in listed["prompts"]}
    assert entries["agent_runs.system"]["default"] == agent_runs.SYSTEM
    assert entries["agent_runs.system"]["override"] is None
    detail = run(actions.call("hive.prompt.get", {"key": "agent_runs.system"}, context))
    assert detail["default"] == agent_runs.SYSTEM
    assert detail["effective"] == agent_runs.SYSTEM
    assert run(actions.call("hive.prompt.get", {"key": "no.such.prompt"}, context)) is None
    assert actions.ACTIONS["hive.prompt.set"].access == "write"
    assert actions.ACTIONS["hive.prompt.reset"].access == "write"


def test_prompt_write_actions_require_an_admin_and_base_rev():
    from pydantic import ValidationError
    from biflok import agent_runs

    person = CallContext.for_person("fixture-person", is_admin=False)
    admin = CallContext.for_person("fixture-admin", is_admin=True)
    with pytest.raises(actions.ActionError) as error:
        run(actions.call(
            "hive.prompt.set",
            {"key": "agent_runs.system", "body": "Changed.", "base_rev": 0},
            person,
        ))
    assert error.value.code == "forbidden"
    with pytest.raises(actions.ActionError) as error:
        run(actions.call(
            "hive.prompt.reset", {"key": "agent_runs.system", "base_rev": 0}, person,
        ))
    assert error.value.code == "forbidden"
    with pytest.raises(ValidationError):
        run(actions.call("hive.prompt.set", {"key": "agent_runs.system", "body": "Changed."}, admin))
    assert agent_runs.SYSTEM == run(actions.call(
        "hive.prompt.get", {"key": "agent_runs.system"}, admin,
    ))["default"]


def test_context_author_and_validation():
    context = CallContext.for_bee("scout", "alice", via="chat", turn_id=5)
    assert context.author.kind == "bee" and context.author.ref == "scout"
    assert context.turn_id == 5
    assert context.via == "chat"
    with pytest.raises(ValueError):
        CallContext(via="carrier-pigeon")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        CallContext(author_kind="alien")  # type: ignore[arg-type]
