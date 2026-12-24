"""HB-38 review: clean refusals before a write, read actions of mixed tools, dinner set_by.

P1: a health write refused by its own check before anything is written (the kcal floor) is
marked ``refused_before_write``; the pipeline lets the model read the reason instead of
ending the turn with the UNCERTAIN text. P2: the guard counts a mixed tool's read action
(``health.shopping`` gap, ``health.cycle`` status, ``health.facts`` list) as a read. P3: a
coach ``set_by`` on ``health.dinner_set`` is refused before the confirmation gate.
"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from biflok import pipeline
from biflok.health import guard, notes
from biflok.tools.execution import Decision
from biflok.tools.health import READ_ACTIONS, health_tools, reads_only
from fixtures.fake_healthhub import FakeHealthHub
from test_health_chat import Model, NoteStub, run_turn, text_reply, tool_reply
from test_health_tools_write_b1 import PRINCIPAL, build, call_write

FLOOR_ARGS = {"sex": "female", "birthdate": "1988-04-12", "height_cm": 168,
              "start_weight_kg": 68, "kcal_target": 1100}


# --- P1 -------------------------------------------------------------------------------------

def test_pipeline_honours_the_refused_before_write_flag_only_for_health_tools() -> None:
    refused = Decision(status="unverified", tool="health.profile_set", verified=False,
                       data={"outcome": "error", "error": "invalid", "refused_before_write": True})
    assert pipeline.refused_before_write("health.profile_set", refused) == "invalid"
    assert pipeline.refusal("health.profile_set", refused) == "invalid"
    plain = refused.model_copy(update={"data": {"outcome": "error", "error": "invalid"}})
    assert pipeline.refused_before_write("health.profile_set", plain) is None
    applied = refused.model_copy(update={"status": "applied"})
    assert pipeline.refused_before_write("health.profile_set", applied) is None
    # A remote HTTP tool's body is untrusted: the flag must not hide a write it may have made.
    spoof = refused.model_copy(update={"tool": "http.remote_write"})
    assert pipeline.refused_before_write("http.remote_write", spoof) is None


def test_profile_floor_refusal_is_marked_refused_before_write() -> None:
    fake = FakeHealthHub()
    tools = build(transport=httpx.MockTransport(fake.handler))
    decision, _ = call_write(tools, "health.profile_set", FLOOR_ARGS)
    assert decision.status == "unverified"
    assert decision.data["refused_before_write"] is True
    assert "safe floor" in decision.data["message"]
    assert fake.calls == []


class TestChatRefusal:
    def test_floor_refusal_reaches_the_model_and_the_reply_is_not_uncertain(self) -> None:
        model = Model([tool_reply("health.profile_set", FLOOR_ARGS),
                       text_reply("I can't set 1100 kcal: your safe floor is about 1517 kcal a day.")])
        with patch.object(notes, "take_note", NoteStub()):
            result, fake, _ = asyncio.run(run_turn(model, text="Put me on 1100 kcal a day."))
        assert result.text == "I can't set 1100 kcal: your safe floor is about 1517 kcal a day."
        assert pipeline.UNCERTAIN not in result.text
        assert len(model.requests) == 2
        tool_message = model.requests[1]["messages"][-1]["content"]
        assert "safe floor" in tool_message
        assert not any(call["path"] == "/profile" and call["method"] == "PATCH" for call in fake.calls)
        assert result.writes == ()


# --- P2 -------------------------------------------------------------------------------------

@pytest.mark.parametrize("tool_id, args, write", [
    ("health.shopping", {"action": "gap"}, False),
    ("health.shopping", {}, False),
    ("health.shopping", {"action": "add", "items": [{"name": "eggs"}]}, True),
    ("health.cycle", {"action": "status"}, False),
    ("health.cycle", {"action": "settings"}, False),
    ("health.cycle", {"action": "log", "day": "2026-02-05"}, True),
    ("health.facts", {"action": "list"}, False),
    ("health.facts", {"action": "propose", "kind": "note", "title": "x"}, True),
    ("health.memory", {}, False),
    ("health.memory", {"action": "save"}, True),
    ("health.dinner_proposal", {"action": "list"}, False),
    ("health.dinner_proposal", {"action": "propose"}, True),
    ("health.food_log", {"action": "list"}, True),
    ("health.day_log", {}, False),
])
def test_is_write_decides_by_tool_and_action(tool_id: str, args: dict[str, Any], write: bool) -> None:
    assert guard.is_write(tool_id, args) is write
    record = guard.ToolCallRecord(tool_id=tool_id, ok=True, verified=False, args=args)
    assert record.write is write


def test_read_actions_match_the_registered_tools() -> None:
    async def open_account() -> Any:
        return None

    tools = {tool.id: tool for tool in health_tools(
        object(), None, PRINCIPAL, open_account=open_account, writes=True)}
    for tool_id, (default, reads) in READ_ACTIONS.items():
        field = tools[tool_id].arguments.model_fields["action"]
        assert field.default == default, tool_id
        actions = set(field.annotation.__args__)
        assert reads < actions, tool_id  # every mixed tool has at least one write action
        assert reads_only(tool_id, {}) is True


def test_a_read_action_does_not_hide_a_false_claim() -> None:
    calls = [guard.ToolCallRecord("health.shopping", True, False, {"action": "gap"}, "gap")]
    first = guard.guard("Logged your lunch.", calls, date(2026, 2, 5), is_retry=False)
    assert first.retry_reason == "claim" and first.can_retry and not first.wrote


# --- P3 -------------------------------------------------------------------------------------

@pytest.mark.parametrize("set_by", ["Hale", "dietcoach", "coach-evening"])
def test_coach_set_by_is_refused_before_confirmation_is_asked(set_by: str) -> None:
    fake = FakeHealthHub()
    tools = build(transport=httpx.MockTransport(fake.handler))
    decision, _ = call_write(tools, "health.dinner_set",
                             {"day": "2026-02-05", "name": "Roast", "set_by": set_by})
    assert decision.reason != "confirmation_required"
    assert decision.status == "unverified" and decision.data["refused_before_write"] is True
    assert "human" in decision.data["message"]
    assert fake.calls == []


def test_human_set_by_still_needs_confirmation() -> None:
    fake = FakeHealthHub()
    tools = build(transport=httpx.MockTransport(fake.handler))
    decision, _ = call_write(tools, "health.dinner_set",
                             {"day": "2026-02-05", "name": "Roast", "set_by": "Alice Test"})
    assert decision.status == "denied" and decision.reason == "confirmation_required"
    assert fake.calls == []
