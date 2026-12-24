"""HG-14: the quantity-ambiguity precheck, the bulk clears and the guard's clear claims.

No database: HealthHub answers through ``httpx.MockTransport`` and every request is kept.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from biflok import pipeline
from biflok.health import guard as health_guard
from biflok.health.chat import _record
from biflok.health.guard import CLEAR_HONEST_TEXT, ToolCallRecord, guard
from biflok.health.quantity import ambiguous_quantity
from biflok.identity import Principal
from biflok.tools.execution import Budget, Decision, Executor
from biflok.tools.health import health_tools
from biflok.tools.ledger import MemoryLedger
from biflok.tools.media import Account
from biflok.tools.policy import Actor, Approvals, Context, action_key
from biflok.tools.registry import Registry

PRINCIPAL = Principal("hugo", "recognized", "test", kind="adult")
ACCOUNT = Account("https://health.example", "healthhub-fixture-token", None)
TODAY = date(2026, 12, 22)


class Hub:
    """A HealthHub stand-in: a shopping list, per-path failures and every request kept."""

    def __init__(self, items: list[dict[str, Any]] | None = None,
                 fail: set[str] | None = None) -> None:
        self.items = list(items or [])
        self.fail = fail or set()
        self.requests: list[tuple[str, str, dict[str, str]]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/api/agent/v1", 1)[-1]
        query = dict(request.url.params)
        self.requests.append((request.method, path, query))
        if path in self.fail:
            return httpx.Response(500, json={"error": {"code": "boom", "message": "boom"}})
        if request.method == "GET" and path == "/shopping":
            wanted = query.get("filter", "")
            rows = [row for row in self.items
                    if wanted in ("", "all") or (wanted == "checked") == row.get("checked", False)]
            return httpx.Response(200, json={"items": rows})
        if request.method == "DELETE" and path.startswith("/shopping/"):
            item_id = int(path.rsplit("/", 1)[1])
            row = next((row for row in self.items if row["id"] == item_id), None)
            if row is None:
                return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
            self.items.remove(row)
            return httpx.Response(200, json={"removed": {"id": item_id, "name": row["name"]}})
        if request.method == "DELETE" and (path.startswith("/meal-plan/") or path.startswith("/dinners/")):
            day = path.split("/")[2]
            return httpx.Response(200, json={"cleared": [{"date": day}] if day.endswith("02") else []})
        if request.method == "POST":
            return httpx.Response(200, json={"id": 7, "date": "2026-12-22"})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})

    def writes(self) -> list[tuple[str, str]]:
        return [(method, path) for method, path, _ in self.requests if method != "GET"]


def tools_for(hub: Hub) -> dict[str, Any]:
    tools = health_tools(object(), None, PRINCIPAL, open_account=AsyncMock(return_value=ACCOUNT),
                         transport=httpx.MockTransport(hub.handler), writes=True)
    return {tool.id: tool for tool in tools}


def invoke(hub: Hub, tool_id: str, values: dict[str, Any], *, approved: bool = False,
           ask: Any = None) -> Decision:
    tools = tools_for(hub)
    approvals = Approvals(b"test")
    context = Context(uuid4(), Actor(PRINCIPAL.person_key, "adult"), allow_writes=True)
    if approved:
        payload = tools[tool_id].arguments.model_validate(values).model_dump(mode="json")
        context = replace(context, confirmation=approvals.issue(action_key(context, tool_id, payload)))
    executor = Executor(Registry(list(tools.values())), MemoryLedger(), approvals,
                        request_confirmation=ask)
    return asyncio.run(executor.invoke(tool_id, values, context, Budget()))


# --- Gap B: the ported n8n regex --------------------------------------------------------

@pytest.mark.parametrize("text, first, second, unit", [
    ("200 or 300 g rice", "200", "300", "g"),               # n8n's own form
    ("I had 200 or 300 grams of pasta", "200", "300", "grams"),
    ("200, 300 g oats", "200", "300", "g"),                 # n8n comma
    ("two or three hundred grams", "two", "three hundred", "grams"),  # n8n number words
    ("250 sorry 300 ml milk", "250", "300", "ml"),          # n8n correction words
    ("200 i mean 250 g", "200", "250", "g"),
    ("200-300g chicken", "200", "300", "g"),                # digit range
    ("200–300 g chicken", "200", "300", "g"),               # en dash
    ("200/300 g skyr", "200", "300", "g"),                  # slash
    ("200 eller 300 g ris", "200", "300", "g"),             # Danish
    ("2 nej 3 dl mælk", "2", "3", "dl"),
    ("1 kg rettere 2 kg", None, None, None),                # unit after the first amount: not a pair
    ("2 i stedet 3 kg kartofler", "2", "3", "kg"),
    ("1.5-2 l water", "1.5", "2", "l"),
])
def test_ambiguous_amounts_are_found(text: str, first: str | None, second: str | None,
                                     unit: str | None) -> None:
    found = ambiguous_quantity(text)
    if first is None:
        assert found is None
        return
    assert found is not None
    assert (found.first, found.second, found.unit) == (first, second, unit)


@pytest.mark.parametrize("text", [
    "2 or 3 apples",              # no unit: n8n did not ask, neither do we
    "1-2 slices of bread",
    "2026-12-22 breakfast",       # dates
    "10/12 200 g kylling",
    "10-11 breakfast",            # times
    "12:30-13:00 lunch",
    "1,5 kg kartofler",           # Danish decimal comma
    "twenty-five g almonds",      # one spoken amount
    "rice 150g, chicken 200g",    # two foods, one amount each
    "200 g, 300 g",
    "3 eggs and 2 or 3 green beans",
])
def test_unambiguous_text_is_left_alone(text: str) -> None:
    assert ambiguous_quantity(text) is None


def test_food_log_with_an_ambiguous_amount_is_refused_before_any_healthhub_call() -> None:
    hub = Hub()
    decision = invoke(hub, "health.food_log", {"day": "2026-12-22", "meal": "lunch",
                                               "items": "Rice, 200 or 300 g"})
    assert hub.requests == []
    assert decision.status == "unverified"
    assert decision.data and decision.data["refused_before_write"] is True
    assert decision.data["error"] == "ambiguous_quantity"
    assert decision.data["choices"] == ["200", "300"]
    assert "Ask the person which amount" in decision.data["message"]
    assert pipeline.refused_before_write("health.food_log", decision) == "ambiguous_quantity"


@pytest.mark.parametrize("tool_id, values", [
    ("health.food_log", {"day": "2026-12-22", "meal": "lunch", "items": "Rice 200-300g"}),
    ("health.food_log", {"day": "2026-12-22", "meal": "lunch", "items": "Bowl",
                         "components": [{"name": "rice", "amount": "200 eller 300 g"}]}),
    ("health.food_amend", {"entry_id": 4, "items": "Pasta 200/300 g"}),
    ("health.lifehub_log", {"action": "log_water", "amount": 300, "notes": "300 or 500 ml"}),
])
def test_every_quantity_write_refuses_an_ambiguous_amount(tool_id: str, values: dict[str, Any]) -> None:
    hub = Hub()
    decision = invoke(hub, tool_id, values)
    assert hub.requests == []
    assert decision.data and decision.data["refused_before_write"] is True
    assert decision.data["error"] == "ambiguous_quantity"


def test_a_portion_estimate_in_the_notes_is_logged() -> None:
    # The model writes its own estimates in notes (a photo log); only the food itself is checked.
    hub = Hub()
    decision = invoke(hub, "health.food_log", {"day": "2026-12-22", "meal": "lunch",
                                               "items": "Chicken salad", "notes": "about 150-200 g chicken"})
    assert decision.status == "applied"
    assert hub.writes() == [("POST", "/food-log")]


def test_a_clear_amount_is_logged() -> None:
    hub = Hub()
    decision = invoke(hub, "health.food_log", {"day": "2026-12-22", "meal": "lunch",
                                               "items": "2 or 3 apples, rice 250 g"})
    assert decision.status == "applied"
    assert hub.writes() == [("POST", "/food-log")]


# --- Gap C: shopping clear -------------------------------------------------------------

ROWS = [
    {"id": 1, "name": "Oats", "source": "agent", "checked": False},
    {"id": 2, "name": "Milk", "source": "agent", "checked": True},
    {"id": 3, "name": "Coffee", "source": "manual", "checked": False},
]


def test_shopping_clear_asks_for_confirmation_before_any_healthhub_call() -> None:
    hub = Hub([dict(row) for row in ROWS])
    labels: list[Any] = []

    def ask(tool_id: str, payload: dict[str, Any], ctx: Context, fingerprint: str, label: Any) -> str:
        labels.append(label)
        return "Clear the whole shopping list? Say yes."

    decision = invoke(hub, "health.shopping", {"action": "clear"}, ask=ask)
    assert decision.reason == "confirmation_required"
    assert hub.requests == [] and labels == ["clear the whole shopping list"]
    # The other actions still run without a question.
    assert invoke(hub, "health.shopping", {"action": "remove", "item_id": 1}).status == "applied"


def test_shopping_clear_removes_agent_rows_and_reports_the_rest_honestly() -> None:
    hub = Hub([dict(row) for row in ROWS])
    decision = invoke(hub, "health.shopping", {"action": "clear"}, approved=True)
    assert decision.status == "applied"
    data = decision.data or {}
    assert ("GET", "/shopping", {"filter": "all"}) in hub.requests
    assert hub.writes() == [("DELETE", "/shopping/1"), ("DELETE", "/shopping/2")]
    assert data["outcome"] == "partial" and data["removed"] == ["Oats", "Milk"]
    assert [row["name"] for row in data["kept"]] == ["Coffee"]
    assert "do not say everything was cleared" in data["message"]


def test_shopping_clear_reports_failed_items_by_name() -> None:
    hub = Hub([dict(row) for row in ROWS[:2]], fail={"/shopping/2"})
    data = invoke(hub, "health.shopping", {"action": "clear"}, approved=True).data or {}
    assert data["outcome"] == "partial" and data["removed"] == ["Oats"]
    assert [row["name"] for row in data["failed"]] == ["Milk"]


def test_shopping_clear_with_every_delete_failing_is_an_error() -> None:
    hub = Hub([dict(row) for row in ROWS[:2]], fail={"/shopping/1", "/shopping/2"})
    data = invoke(hub, "health.shopping", {"action": "clear"}, approved=True).data or {}
    assert data["outcome"] == "error" and data["removed"] == []
    assert len(data["failed"]) == 2


def test_shopping_clear_is_idempotent_and_checked_scope_filters() -> None:
    hub = Hub([dict(row) for row in ROWS[:2]])
    data = invoke(hub, "health.shopping", {"action": "clear", "scope": "checked"}, approved=True).data or {}
    assert ("GET", "/shopping", {"filter": "checked"}) in hub.requests
    assert data["outcome"] == "cleared" and data["removed"] == ["Milk"]
    hub.items = []
    again = invoke(hub, "health.shopping", {"action": "clear"}, approved=True).data or {}
    assert again["outcome"] == "cleared" and again["already_empty"] is True


# --- Gap C: meal plan clear_week -------------------------------------------------------

def test_clear_week_loops_seven_days_of_personal_meals_and_leaves_dinner_alone() -> None:
    hub = Hub()
    tools = tools_for(hub)
    assert tools["health.meal_plan_clear_week"].confirmation is True
    assert invoke(hub, "health.meal_plan_clear_week", {"week_start": "2026-12-28"}).reason \
        == "confirmation_required"
    assert hub.requests == []
    decision = invoke(hub, "health.meal_plan_clear_week", {"week_start": "2026-12-28"}, approved=True)
    writes = hub.writes()
    assert len(writes) == 21 and all(path.startswith("/meal-plan/") for _, path in writes)
    assert writes[0] == ("DELETE", "/meal-plan/2026-12-28/breakfast")
    assert writes[-1] == ("DELETE", "/meal-plan/2027-01-03/snack")
    data = decision.data or {}
    assert data["outcome"] == "cleared" and (data["from"], data["to"]) == ("2026-12-28", "2027-01-03")


def test_clear_week_with_dinner_and_a_failing_slot_is_partial() -> None:
    hub = Hub(fail={"/meal-plan/2026-12-30/lunch"})
    data = invoke(hub, "health.meal_plan_clear_week",
                  {"week_start": "2026-12-28", "include_dinner": True}, approved=True).data or {}
    assert sum(path.startswith("/dinners/") for _, path in hub.writes()) == 7
    assert data["outcome"] == "partial"
    assert data["failed"] == [{"day": "2026-12-30", "meal": "lunch",
                               "error": data["failed"][0]["error"]}]


# --- Output guard: bulk clear claims -----------------------------------------------------

CLEAR_OK = ToolCallRecord("health.shopping", ok=True, verified=True, args={"action": "clear"})
CLEAR_PARTIAL = ToolCallRecord("health.shopping", ok=True, verified=True, args={"action": "clear"},
                               result_ref="partial clear")
WEEK_OK = ToolCallRecord("health.meal_plan_clear_week", ok=True, verified=True,
                         args={"week_start": "2026-12-28"})


@pytest.mark.parametrize("reply", [
    "Cleared the whole shopping list.",
    "Done - I've emptied your shopping list.",
    "Removed everything from the list.",
    "Your shopping list is now empty.",
    "I've cleared the week's meal plan.",
    "Jeg har ryddet hele indkøbslisten.",
])
def test_a_bulk_clear_claim_without_a_clear_call_is_retried_then_made_honest(reply: str) -> None:
    first = guard(reply, [], TODAY)
    assert first.retry_reason == "claim" and "clear_claim" in first.note_kinds()
    second = guard(reply, [], TODAY, is_retry=True)
    assert second.text.startswith(CLEAR_HONEST_TEXT)


def test_a_bulk_clear_claim_after_a_partial_clear_is_replaced_without_a_retry() -> None:
    result = guard("Cleared the whole shopping list. Anything else?", [CLEAR_PARTIAL], TODAY)
    assert result.retry_reason is None and result.wrote is True
    assert result.text.startswith(CLEAR_HONEST_TEXT) and "Anything else?" in result.text
    assert "Cleared the whole" not in result.text


@pytest.mark.parametrize("reply, calls", [
    ("Cleared the whole shopping list.", [CLEAR_OK]),
    ("I've cleared the week's meal plan.", [WEEK_OK]),
    ("Removed the milk from your list.", [ToolCallRecord(
        "health.shopping", ok=True, verified=True, args={"action": "remove", "item_id": 2})]),
    ("I couldn't clear everything - Coffee is still on the list.", [CLEAR_PARTIAL]),
    ("Your shopping list is empty.", [ToolCallRecord("health.shopping", ok=True, verified=False,
                                                     args={"action": "list"})]),
])
def test_true_or_non_claims_pass(reply: str, calls: list[ToolCallRecord]) -> None:
    result = guard(reply, calls, TODAY)
    assert result.retry_reason is None and result.text == reply


def test_the_chat_record_marks_a_partial_clear() -> None:
    decision = Decision(status="applied", tool="health.shopping", verified=True,
                        data={"outcome": "partial", "removed": ["Oats"]})
    record = _record("health.shopping", {"action": "clear"}, decision)
    assert record.ok and record.result_ref.startswith("partial")
    assert not health_guard._complete_clear(record)
