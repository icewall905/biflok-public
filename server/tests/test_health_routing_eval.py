"""HB-30: health routing cases and household-persona health tool selection.

The routing corpus carries English and Danish nutrition/health utterances that must route
to the ``nutrition`` expert. The policy corpus carries persona utterances with their exact
expected ``selected_tools``; the selection is keyword based (``pipeline.matching_tools``)
and the write tools appear only when the caller allows writes. Both suites are synthetic
and need no database, model, network or Household text.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

from biflok import pipeline
from biflok.identity import Principal
from biflok.routing.catalog import Catalog
from biflok.routing.engine import ModelRoute, Router, RoutingInput
from biflok.tools.health import health_tools
from biflok.tools.media import Account

ROOT = Path(__file__).resolve().parents[2]
ROUTING_CASES = json.loads((ROOT / "eval/routing_cases.json").read_text())
TOOL_CASES = json.loads((ROOT / "eval/tool_cases.json").read_text())
HEALTH_ROUTING = [case for case in ROUTING_CASES if case["id"].startswith("health-")]
HEALTH_TOOLS = [case for case in TOOL_CASES if "selected_tools" in case]

ENGINE = object()  # sentinel: health_tools binds its lazy account opener, never touches it
ACCOUNT = Account("https://health.example", "healthhub-fixture-token", None)
PRINCIPAL = Principal("resident", "verified", "ha_user", (), "adult")


async def stub_classifier(*_):
    """The offline classifier used by tools/eval.py: it ignores every ambiguous turn."""
    return ModelRoute(expert="generalist", capabilities=["general"], confidence=.9, ignore=True)


def route(case: dict):
    return asyncio.run(Router(Catalog(), classifier=stub_classifier).route(
        RoutingInput.model_validate(case["input"])))


def selected_health_ids(utterance: str, *, writes: bool) -> tuple[list[str], set[str]]:
    tools = health_tools(ENGINE, None, PRINCIPAL, open_account=AsyncMock(return_value=ACCOUNT),
                         writes=writes)
    matched = [tool for tool in pipeline.matching_tools(tools, utterance)
               if tool.id.startswith("health.")]
    return sorted(tool.id for tool in matched), {tool.access for tool in matched}


def test_the_routing_corpus_has_enough_health_cases_in_both_languages() -> None:
    assert len(HEALTH_ROUTING) >= 30
    ids = [case["id"] for case in HEALTH_ROUTING]
    assert any(case_id.endswith("-en") for case_id in ids)
    assert any(case_id.endswith("-da") for case_id in ids)
    for case in HEALTH_ROUTING:
        assert case["expert"] == "nutrition", case["id"]
        assert case["capabilities"] == ["nutrition"], case["id"]


def test_every_health_routing_case_routes_to_nutrition() -> None:
    for case in HEALTH_ROUTING:
        result = route(case)
        assert (result.lane, result.expert, result.capabilities) == ("tier1", "nutrition", ["nutrition"]), case["id"]


def test_the_policy_corpus_carries_health_tool_selection_cases() -> None:
    assert len(HEALTH_TOOLS) >= 15
    ids = [case["id"] for case in HEALTH_TOOLS]
    assert any(case_id.endswith("-en") for case_id in ids)
    assert any(case_id.endswith("-da") for case_id in ids)


def test_health_tool_cases_select_exactly_the_expected_tools_and_access() -> None:
    for case in HEALTH_TOOLS:
        writes = bool(case["request"].get("allow_writes", False))
        ids, access = selected_health_ids(case["request"]["utterance"], writes=writes)
        assert ids == case["selected_tools"], case["id"]
        if writes:
            assert "write" in access, case["id"]
        else:
            assert access and access == {"read"}, case["id"]


def test_health_tool_persona_utterances_route_to_the_nutrition_expert() -> None:
    for case in HEALTH_TOOLS:
        result = route({"id": case["id"], "input": {"text": case["request"]["utterance"]}})
        assert (result.lane, result.expert, result.capabilities) == ("tier1", "nutrition", ["nutrition"]), case["id"]
