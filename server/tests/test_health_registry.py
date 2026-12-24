"""HB-09: health tools join the turn registry and the Hive tool catalogue.

No database or network is needed: the registry only binds lazy account openers, and
grant validation runs against the built-in tool catalogue through ``_tool_catalog``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from biflok import pipeline
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.hive import actions
from biflok.hive import schema as hive_schema
from biflok.hive.context import CallContext
from biflok.identity import Principal
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.tools.health import health_tools
from biflok.tools.media import Account
from biflok.tools.policy import Approvals

ENGINE = object()  # sentinel: health_tools binds its lazy account opener, never touches it
ACCOUNT = Account("https://health.example", "healthhub-fixture-token", None)
PRINCIPAL = Principal("resident", "verified", "ha_user", (), "adult")


def _health(writes: bool) -> dict[str, object]:
    return {tool.id: tool for tool in health_tools(
        ENGINE, None, PRINCIPAL, open_account=AsyncMock(return_value=ACCOUNT), writes=writes)}


ALL_TOOLS = _health(writes=True)
READ_TOOLS = _health(writes=False)
ALL_IDS = frozenset(ALL_TOOLS)
WRITE_IDS = frozenset(tool.id for tool in ALL_TOOLS.values() if tool.access == "write")
WRITE_ONLY_IDS = ALL_IDS - set(READ_TOOLS)  # tools that only appear with writes=True


def wiring_state(db=ENGINE) -> SimpleNamespace:
    return SimpleNamespace(
        router=Router(Catalog()), db=db, bridge=BridgeCache(), configured_tools=[],
        client=None, approvals=Approvals(b"fixture-key"), secret_box=None,
        settings=Settings(api_key="fixture",
                          primary=Backend(url="http://model.test/v1", model="fixture")),
    )


def adult_turn(permissions: dict | None = None, kind: str = "adult",
               trust: str = "verified") -> Turn:
    turn = Turn(text="show my health", user_id="ha-user-1")
    turn._principal = Principal("resident", trust, "ha_user", (), kind, False, permissions)
    return turn


def health_ids(registry) -> set[str]:
    return {tool_id for tool_id in registry.tools if tool_id.startswith("health.")}


def test_health_tools_match_the_expected_catalogue_and_confirmation_flags() -> None:
    assert len(ALL_IDS) == 51
    assert len(READ_TOOLS) == 30
    assert len(WRITE_IDS) == 31
    assert {
        # health.dinner_set asks through confirmation_check (a coach set_by is refused first).
        tool_id for tool_id, tool in ALL_TOOLS.items()
        if tool.confirmation or tool.confirmation_check is not None
    } == {
        "health.food_delete", "health.saved_food_delete", "health.workout_delete",
        "health.dinner_set", "health.dinner_clear",
        # HG-14: the bulk clears (health.shopping asks only for action clear).
        "health.meal_plan_clear_week", "health.shopping",
    }


def test_an_adult_reader_gets_every_health_tool_with_writes_allowed() -> None:
    turn = adult_turn()
    assert pipeline.allows_device_writes(turn._principal)
    registry = pipeline.turn_registry(wiring_state(), turn)
    assert health_ids(registry) == ALL_IDS
    for tool_id, expected in ALL_TOOLS.items():
        actual = registry.tools[tool_id]
        assert (actual.access, actual.confirmation) == (expected.access, expected.confirmation)
        assert actual.keywords == expected.keywords


def test_without_device_writes_only_the_read_health_tools_are_offered() -> None:
    turn = adult_turn(permissions={"verified": {"device_writes": False}})
    assert not pipeline.allows_device_writes(turn._principal)
    registry = pipeline.turn_registry(wiring_state(), turn)
    assert health_ids(registry) == set(READ_TOOLS)
    assert {tool_id for tool_id in health_ids(registry)
            if registry.tools[tool_id].access != "read"} == set()
    assert any(registry.tools[tool_id].confirmation for tool_id in health_ids(registry)) is False
    assert WRITE_ONLY_IDS.isdisjoint(health_ids(registry))
    assert len(WRITE_ONLY_IDS) == 21


def test_no_health_tools_for_people_without_an_adult_reader() -> None:
    child = adult_turn(kind="child")
    household = Turn(text="show my health")
    household._principal = Principal(None, "household", "satellite", shared=True)
    group = adult_turn()
    group._principal = Principal("resident", "verified", "matrix", (), "adult", True)
    for turn in (child, household, group):
        registry = pipeline.turn_registry(wiring_state(), turn)
        assert health_ids(registry) == set(), (turn._principal.kind, turn._principal.source)


def test_without_an_engine_no_health_tools_are_bound() -> None:
    registry = pipeline.turn_registry(wiring_state(db=None), adult_turn())
    assert health_ids(registry) == set()


def test_a_health_tool_without_a_connected_account_reports_not_connected() -> None:
    tools = {tool.id: tool for tool in health_tools(
        ENGINE, None, PRINCIPAL, open_account=AsyncMock(return_value=None), writes=False)}

    async def call():
        tool = tools["health.context"]
        return await tool.handler(tool.arguments.model_validate({}))

    result = asyncio.run(call())
    assert result.data == {"outcome": "not_connected",
                           "message": "Connect HealthHub under Accounts first."}
    assert result.verified is False


def test_virtual_tool_sets_cover_every_health_tool_and_access_level() -> None:
    virtual = {tool_id for tool_id in actions.VIRTUAL_TOOL_IDS if tool_id.startswith("health.")}
    virtual_writes = {tool_id for tool_id in actions.VIRTUAL_WRITE_TOOLS
                      if tool_id.startswith("health.")}
    assert virtual == ALL_IDS
    assert virtual_writes == WRITE_IDS


def test_tool_catalog_and_actions_catalog_mark_health_tools_and_access() -> None:
    context = CallContext.for_person("resident", is_admin=True, tool_registry=[])
    known, access_map, roles_map = actions._tool_catalog(context)
    assert ALL_IDS <= known
    for tool_id in ALL_IDS:
        assert access_map[tool_id] == ("write" if tool_id in WRITE_IDS else "read"), tool_id
        assert ALL_TOOLS[tool_id].roles == frozenset({"adult"})
    catalog = asyncio.run(actions.call("hive.tools.catalog", {}, context))["tools"]
    entries = {entry["id"]: entry for entry in catalog}
    for tool_id in ALL_IDS:
        assert entries[tool_id] == {
            "id": tool_id,
            "access": "write" if tool_id in WRITE_IDS else "read",
            "description": "Built-in tool.",
            "confirmation": False,
        }


def test_person_tool_permissions_include_health_reads_and_writes_by_default() -> None:
    context = CallContext.for_person("resident", is_admin=True, tool_registry=[])
    known, access_map, roles_map = actions._tool_catalog(context)
    allowed = actions._person_allowed_tools("adult", None, known, access_map, roles_map)
    assert ALL_IDS <= allowed
    assert "health.*" in allowed
    restricted = actions._person_allowed_tools(
        "adult", {"verified": {"device_writes": False}}, known, access_map, roles_map)
    assert {tool_id for tool_id in restricted if tool_id.startswith("health.")} == {
        tool_id for tool_id in ALL_IDS if tool_id not in WRITE_IDS}
    assert "health.*" not in restricted


def test_grant_validation_accepts_health_patterns_and_valid_ids_and_rejects_unknown() -> None:
    context = CallContext.for_person("resident", is_admin=True, tool_registry=[])
    known, _, _ = actions._tool_catalog(context)
    hive_context = hive_schema.HiveContext(known_tools=set(known))

    def validate(grants: list[str]):
        return hive_schema.BeeDef.model_validate({
            "id": "health-grant-test", "name": "Health Grant Test", "role": "custom",
            "description": "Health grant validation fixture.", "tool_grants": grants,
        }, context=hive_context)

    assert validate(["health.*"]).tool_grants == ["health.*"]
    for tool_id in sorted(ALL_IDS):
        assert validate([tool_id]).tool_grants == [tool_id]
    with pytest.raises(ValidationError, match="Unknown tool"):
        validate(["health.no_such_tool"])
    with pytest.raises(ValidationError, match="Unknown tool pattern"):
        validate(["health.no_such_family.*"])
    with pytest.raises(ValidationError, match="Invalid tool grant pattern"):
        validate(["health.*.extra"])


def test_preview_accepts_health_grants_and_warns_that_health_can_change_things() -> None:
    context = CallContext.for_person("resident", is_admin=True, tool_registry=[])
    known, _, _ = actions._tool_catalog(context)
    hive_context = hive_schema.HiveContext(known_tools=set(known))
    model = hive_schema.BeeDef.model_validate({
        "id": "health-preview-test", "name": "Health Preview Test", "role": "custom",
        "description": "Health preview fixture.", "tool_grants": ["health.*"],
    }, context=hive_context)
    rejected, warnings = actions._preview_bee_grants(
        context, model, ["health.*", "health.food_delete", "health.nope"], hive_context)
    assert rejected == [{"grant": "health.nope", "reason": "This tool doesn't exist."}]
    assert "This agent includes tools that can change things." in warnings
