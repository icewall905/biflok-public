"""W2-52 pet activity automations: menu, runner budget, gates, seeds and migration 0059.

Every fixture is synthetic. Model calls go through ``httpx.MockTransport`` and no live
Home Assistant, Matrix, notification, GitHub, registry, web or model call is made.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace
import uuid
from uuid import uuid4

import httpx
import pytest
from dateutil.rrule import rrulestr
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from zoneinfo import ZoneInfo

from biflok.config import Backend, Settings
from biflok.hive import actions, life, pets, runner, schema, seeds, state
from biflok.hive.bees import seed_bees
from biflok.hive.context import CallContext
from biflok.tools.execution import Approvals
from biflok.tools.registry import Tool, ToolArguments, ToolOutput

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    database,
    hive_db,
    requires_database,
    run,
)

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w252_petact_[0-9a-f]{12}")
FIXED_NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

ALL_TOOL_IDS = {
    "web_search", "web.fetch", "news.headlines", "weather",
    "board.list", "board.read", "board.post", "board.reply", "board.react",
    "life.note", "ha.state", "hive.bee.update",
}


def base_seed(**overrides) -> dict:
    value = copy.deepcopy(pets.PIP_SEED)
    value.update(overrides)
    return value


def pet_payload(pet_id: str, *, owner: str, **overrides) -> dict:
    data = {
        "id": pet_id,
        "name": "Synthetic Pet",
        "species": "bumblebee",
        "owner_person": owner,
        "seed": base_seed(),
        "reason": "Create a synthetic pet",
    }
    data.update(overrides)
    return data


async def make_person(
    engine, *, role: str | None = None, kind: str = "adult", key: str | None = None,
    timezone_name: str = "UTC",
) -> tuple[str, str | None]:
    key = key or f"w252-person-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone, enabled)
            VALUES (:key, 'W252 fixture', :kind, :tz, true)
        """), {"key": key, "kind": kind, "tz": timezone_name})
        username = None
        if role is not None:
            username = f"w252-user-{uuid4().hex[:10]}"
            await connection.execute(text("""
                INSERT INTO local_users (username, password_hash, role)
                VALUES (:username, 'fixture-hash', :role)
            """), {"username": username, "role": role})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": key, "username": username})
    return key, username


async def make_regular_bee(engine, bee_id: str | None = None) -> str:
    bee_id = bee_id or f"w252-bee-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO bees (id, name, role, kind, mascot, accent, description, skills,
                prompt, model_role, tool_grants, budget, enabled, rev)
            VALUES (:id, 'Fixture bee', 'worker', 'custom', 'bee', 'honey',
                'Synthetic fixture bee.', ARRAY[]::text[], '', 'primary', ARRAY[]::text[],
                '{"max_seconds": 60, "max_output_tokens": 4096, "max_tool_calls": 8}'::jsonb,
                true, 1)
        """), {"id": bee_id})
    return bee_id


async def create_pet(engine, admin: str, owner: str, pet_id: str, **overrides) -> dict:
    return await actions.call(
        "pet.create", pet_payload(pet_id, owner=owner, **overrides),
        CallContext.for_person(admin, is_admin=True, via="console", engine=engine),
    )


async def activate_pet(engine, admin: str, pet_id: str) -> None:
    await actions.call("pet.update", {
        "id": pet_id, "base_rev": 1, "patch": {"enabled": True},
        "reason": "Enable synthetic pet",
    }, CallContext.for_person(admin, is_admin=True, via="console", engine=engine))


@pytest.fixture(autouse=True)
def whole_menu(monkeypatch):
    """Let the scripted model choose any activity; test_hive_leisure.py covers the weighing."""
    from biflok.hive import leisure

    monkeypatch.setattr(
        leisure, "plan", lambda *args, **kwargs: leisure.Plan(None, pets.ACTIVITY_KEYS),
    )


@pytest.fixture
def activity_db(hive_db):
    async def clean():
        async with hive_db.begin() as connection:
            for table in (
                "run_steps", "automation_runs", "board_reactions", "board_posts",
                "board_threads",
            ):
                await connection.execute(text(f"DELETE FROM {table}"))
            await connection.execute(text("DELETE FROM pet_self_revisions"))
            await connection.execute(text("DELETE FROM pet_profiles"))
            await connection.execute(text("DELETE FROM bee_journal"))
            await connection.execute(text("DELETE FROM bee_life"))
            await connection.execute(text("DELETE FROM definition_revisions"))
            await connection.execute(text("DELETE FROM automations"))
            await connection.execute(text("DELETE FROM schedules"))
            await connection.execute(text("DELETE FROM jobs"))
            await connection.execute(text("DELETE FROM bees"))
            await connection.execute(text("DELETE FROM tool_packs"))
            await connection.execute(text("DELETE FROM local_users WHERE username LIKE 'w252-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'w252-%'"))

    run(clean())
    yield hive_db
    run(clean())


async def fetch_automation(engine, pet_id: str) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT a.id, a.slug, a.kind, a.status, a.condition, a.delivery, a.trigger,
                   a.instruction, a.bee_id, a.schedule_id,
                   s.rrule, s.timezone, s.enabled AS schedule_enabled, s.next_run_at
            FROM automations a LEFT JOIN schedules s ON s.id = a.schedule_id
            WHERE a.bee_id = :bee AND a.kind = 'pet_activity'
            ORDER BY a.id LIMIT 1
        """), {"bee": pet_id})).mappings().first()
    return dict(row) if row is not None else {}


async def fetch_steps(engine, run_id: int) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT seq, kind, name, ok, detail FROM run_steps
            WHERE run_id = :run ORDER BY seq, id
        """), {"run": run_id})
        return [dict(row) for row in rows.mappings()]


async def fetch_journal(engine, bee_id: str) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT kind, text, mood FROM bee_journal j
            LEFT JOIN bee_life l ON l.bee_id = j.bee_id
            WHERE j.bee_id = :bee ORDER BY j.id DESC
        """), {"bee": bee_id})
        return [dict(row) for row in rows.mappings()]


async def fetch_mood(engine, bee_id: str) -> str:
    async with engine.connect() as connection:
        return str(await connection.scalar(text(
            "SELECT mood FROM bee_life WHERE bee_id = :bee"
        ), {"bee": bee_id}))


class Args(ToolArguments):
    query: str = "synthetic"
    value: str = "synthetic"


def fake_tool(tool_id: str, *, seen: list[str] | None = None) -> Tool:
    async def handler(arguments):
        if seen is not None:
            seen.append(tool_id)
        return ToolOutput({"ok": True, "tool": tool_id})

    return Tool(tool_id, "Synthetic test tool", Args, handler, "read")


def make_state(engine, model, *, configured_tools=(), tool_rounds: int = 3):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(model), base_url="http://model.test/v1",
    )
    value = SimpleNamespace(
        client=client,
        settings=Settings(
            api_key="fixture",
            primary=Backend(url="http://model.test/v1", model="fixture"),
            tool_rounds=tool_rounds,
        ),
        approvals=Approvals(b"fixture-key"),
        configured_tools=list(configured_tools),
        db=engine,
        bridge=None,
    )
    return value, client


def content_response(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {
        "content": content,
    }, "finish_reason": "stop"}]})


def tool_response(name: str, arguments: dict, call_id: str = "call-1") -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {
        "content": None,
        "tool_calls": [{
            "id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)},
        }],
    }, "finish_reason": "tool_calls"}]})


FINAL_ANSWER = json.dumps({
    "status": "Done.", "key_facts": {}, "notify": False, "message": "Done.",
})


class SequenceModel:
    """Answer each model request from a script of responses, recording every body."""

    def __init__(self, responses) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        index = len(self.requests) - 1
        if index < len(self.responses):
            item = self.responses[index]
        else:
            item = self.responses[-1]
        if callable(item) and not isinstance(item, httpx.Response):
            return item(body)
        return item


def offered_tools(request: dict) -> set[str]:
    return {
        tool["function"]["name"] for tool in request.get("tools", [])
    }


def is_choice_request(request: dict) -> bool:
    return "activity menu" in json.dumps(request.get("messages", [])).lower() or any(
        "choose one activity" in str(message.get("content") or "").lower()
        for message in request.get("messages", []) if message.get("role") == "user"
    )


class ChoiceThenDo:
    """Distinguish the choice request from the do/tool loop by its prompt."""

    def __init__(self, choice_content: str, do_responses=None) -> None:
        self.choice_content = choice_content
        self.do_responses = list(do_responses or [content_response(FINAL_ANSWER)])
        self.requests: list[dict] = []
        self.do_index = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if is_choice_request(body):
            return content_response(self.choice_content)
        index = self.do_index
        self.do_index += 1
        if index < len(self.do_responses):
            item = self.do_responses[index]
        else:
            item = self.do_responses[-1]
        return item(body) if callable(item) and not isinstance(item, httpx.Response) else item


# ---------------------------------------------------------------------------
# Pure cadence / rrule tests.
# ---------------------------------------------------------------------------


def test_activity_menu_is_closed_with_instructions_descriptions_and_tools():
    assert tuple(pets.ACTIVITIES) == (
        "read_about", "share_find", "comment", "chat", "lurk", "daydream", "idle",
        "weather_remark", "nap", "own_idea", "pursue_goal",
    )
    assert pets.activity_tools("lurk") == {
        "board.forums", "board.list", "board.read", "board.react", "life.note",
    }
    assert pets.activity_tools("daydream") == {"life.note"}
    for key, row in pets.ACTIVITIES.items():
        assert row["instruction"].strip()
        assert row["description"].strip()
        assert row["tools"]
    assert pets.activity_tools("read_about") == {"web_search", "web.fetch", "life.note"}
    assert pets.activity_tools("share_find") == {
        "web_search", "web.fetch", "board.post", "life.note",
    }
    assert pets.activity_tools("comment") == {
        "board.forums", "board.list", "board.read", "board.reply", "board.react", "life.note",
    }
    assert pets.activity_tools("weather_remark") == {"weather", "board.post", "life.note"}
    assert pets.activity_tools("own_idea") == set(pets.PET_ALLOWED_TOOLS)
    assert pets.activity_tools("pursue_goal") == set(pets.PET_ALLOWED_TOOLS)
    assert pets.activity_tools("dance") == frozenset()


@pytest.mark.parametrize("per,turns", [
    ("day", 1), ("day", 2), ("day", 3), ("day", 8), ("day", 24),
    ("hour", 1), ("hour", 2), ("hour", 3), ("hour", 4),
])
def test_activity_rrule_is_valid_and_has_the_requested_turns(per, turns):
    cadence = {"per": per, "turns": turns}
    schedule = pets.activity_schedule(cadence, None, pet_id="pip")
    schema.ScheduleTrigger.model_validate({
        "type": "schedule", "rrule": schedule["rrule"],
        "timezone": schedule["timezone"], "until": None,
    })
    zone = ZoneInfo(schedule["timezone"])
    start = datetime(2026, 1, 1, tzinfo=zone)
    rule = rrulestr(f"RRULE:{schedule['rrule']}", dtstart=start)
    occur = rule.between(start, start + timedelta(days=1), inc=True)
    if per == "day":
        assert len(occur) == turns
        for moment in occur:
            minute = moment.hour * 60 + moment.minute
            assert 8 * 60 <= minute < 22 * 60
        for previous, current in zip(occur, occur[1:]):
            assert current - previous >= timedelta(minutes=5)
    else:
        assert "INTERVAL=" in schedule["rrule"]
        interval = int(dict(
            part.split("=", 1) for part in schedule["rrule"].split(";")
        )["INTERVAL"])
        assert interval == max(15, 60 // turns)
        assert len(occur) >= turns


def test_activity_rrule_respects_quiet_hours_and_uses_their_timezone():
    quiet = {"from": "22:00", "to": "07:00", "timezone": "UTC"}
    schedule = pets.activity_schedule({"per": "day", "turns": 3}, quiet, pet_id="pip")
    assert schedule["timezone"] == "UTC"
    start = datetime(2026, 1, 1, tzinfo=ZoneInfo("UTC"))
    rule = rrulestr(f"RRULE:{schedule['rrule']}", dtstart=start)
    occur = rule.between(start, start + timedelta(days=1), inc=True)
    assert len(occur) == 3
    for moment in occur:
        minute = moment.hour * 60 + moment.minute
        assert 7 * 60 <= minute < 22 * 60
    assert pets.quiet_hours_cover(quiet, datetime(2026, 1, 1, 23, 0, tzinfo=timezone.utc))
    assert pets.quiet_hours_cover(quiet, datetime(2026, 1, 1, 6, 59, tzinfo=timezone.utc))
    assert not pets.quiet_hours_cover(quiet, datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc))


# ---------------------------------------------------------------------------
# Runner: choice fallback, tools per row, budget, summary and live text.
# ---------------------------------------------------------------------------


@requires_database
def test_invalid_or_missing_choice_falls_back_to_nap_without_do_call(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        await runner.save_hive_settings(
            activity_db, admin, runner.HiveSettings(autonomy=True),
        )
        await create_pet(activity_db, admin, owner, "w252-nap-pet")
        await activate_pet(activity_db, admin, "w252-nap-pet")
        auto = await fetch_automation(activity_db, "w252-nap-pet")
        assert auto["status"] == "active"
        bad_replies = [
            "not json at all",
            "",
            '{"why": "no activity"}',
            '{"activity": "dance", "why": "unknown row"}',
            '{"activity": 7, "why": "wrong type"}',
        ]
        for reply in bad_replies:
            model = ChoiceThenDo(
                reply,
                do_responses=[lambda body: pytest.fail("nap must not call the do turn")],
            )
            st, client = make_state(activity_db, model)
            try:
                finished = await runner.run_automation(st, auto["id"])
            finally:
                await client.aclose()
            assert finished is not None and finished.outcome == "success"
            assert len(model.requests) == 1
            assert finished.summary == "nap: had a nap"
            steps = await fetch_steps(activity_db, finished.id)
            fallback = [step for step in steps if step["name"] == "pet.fallback"]
            assert len(fallback) == 1
            assert fallback[0]["detail"]["fallback"] == "nap"
            journal = await fetch_journal(activity_db, "w252-nap-pet")
            assert journal[0]["kind"] == "felt"
            assert journal[0]["text"] == "had a nap"
            assert await fetch_mood(activity_db, "w252-nap-pet") == "sleepy"

    run(scenario())


@requires_database
def test_a_pet_somebody_spoke_to_answers_before_it_chooses(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        await runner.save_hive_settings(activity_db, admin, runner.HiveSettings(autonomy=True))
        await create_pet(activity_db, admin, owner, "w252-answer-pet")
        await activate_pet(activity_db, admin, "w252-answer-pet")
        auto = await fetch_automation(activity_db, "w252-answer-pet")
        asking = CallContext.for_person(owner, is_admin=False, via="console", engine=activity_db)
        mine = await actions.call("board.post", {
            "topic": "Bricks", "body": "Synthetic Pet, do you like bricks?",
        }, asking)
        model = SequenceModel([
            tool_response("board.reply", {
                "post_id": mine["post_id"],
                "body": "Only the warm ones.", "reason": "Answering",
            }),
            content_response(FINAL_ANSWER),
        ])
        st, client = make_state(activity_db, model)
        try:
            finished = await runner.run_automation(st, auto["id"], trigger_kind="mention")
            assert finished is not None and finished.outcome == "success"
            assert finished.summary.startswith("answer: Answered ")
            assert not any(is_choice_request(request) for request in model.requests)
            first = model.requests[0]
            assert "do you like bricks?" in str(first["messages"][1]["content"])
            assert "do you like bricks?" not in str(first["messages"][0]["content"])
            assert offered_tools(first) == set(pets.activity_tools(pets.ANSWER_ACTIVITY))
            async with activity_db.connect() as connection:
                assert await connection.scalar(text(
                    "SELECT count(*) FROM board_posts WHERE author_ref = 'w252-answer-pet'"
                )) == 1
            # Answered: the next turn is a free choice again.
            later = ChoiceThenDo(json.dumps({"activity": "nap", "why": "Tired."}))
            st2, client2 = make_state(activity_db, later)
            try:
                again = await runner.run_automation(st2, auto["id"])
            finally:
                await client2.aclose()
            assert again.summary.startswith("nap")
        finally:
            await client.aclose()

    run(scenario())


@requires_database
def test_tools_are_limited_to_each_activity_row_and_summary_uses_activity(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        await runner.save_hive_settings(
            activity_db, admin, runner.HiveSettings(autonomy=True),
        )
        await create_pet(activity_db, admin, owner, "w252-tools-pet")
        await activate_pet(activity_db, admin, "w252-tools-pet")
        auto = await fetch_automation(activity_db, "w252-tools-pet")
        assert auto["condition"] == "always"
        assert auto["delivery"]["mode"] == "silent"
        configured = [
            fake_tool(tool_id) for tool_id in (
                "web_search", "web.fetch", "news.headlines", "weather",
                "ha.state", "hive.bee.update",
            )
        ]
        for activity in (
            "read_about", "share_find", "comment", "weather_remark",
            "own_idea", "pursue_goal",
        ):
            model = ChoiceThenDo(
                json.dumps({"activity": activity, "why": f"Because {activity} fits."}),
                do_responses=[content_response(FINAL_ANSWER)],
            )
            st, client = make_state(activity_db, model, configured_tools=configured)
            try:
                finished = await runner.run_automation(st, auto["id"])
            finally:
                await client.aclose()
            assert finished is not None and finished.outcome == "success"
            assert finished.summary == f"{activity}: Because {activity} fits."
            # Choice, do, the keep-going asks of this activity and the reflection.
            assert len(model.requests) == 3 + pets.KEEP_GOING_ASKS.get(activity, 0)
            choice, do = model.requests[:2]
            choice_text = json.dumps(choice.get("messages", [])).lower()
            for key in pets.ACTIVITIES:
                assert key in choice_text
            assert do.get("tools")
            assert offered_tools(do) == set(pets.activity_tools(activity))
            assert "ha.state" not in offered_tools(do)
            assert "hive.bee.update" not in offered_tools(do)
        live = await state.bee_state(activity_db, "w252-tools-pet")
        assert live is not None
        assert live["text"] == "pursue_goal: Because pursue_goal fits."

    run(scenario())


@requires_database
def test_activity_budget_is_a_soft_limit_that_asks_the_pet_to_wrap_up(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        await runner.save_hive_settings(
            activity_db, admin, runner.HiveSettings(autonomy=True),
        )
        await create_pet(activity_db, admin, owner, "w252-budget-pet")
        await activate_pet(activity_db, admin, "w252-budget-pet")
        async with activity_db.connect() as connection:
            rev = (await connection.execute(text(
                "SELECT rev FROM bees WHERE id = 'w252-budget-pet'"
            ))).scalar_one()
        # The pet's budget is editable from Edit bee and is the soft limit of a turn.
        await actions.call("hive.bee.update", {
            "id": "w252-budget-pet", "base_rev": rev,
            "patch": {"budget": {"max_seconds": 120, "max_output_tokens": 4096, "max_tool_calls": 3}},
            "reason": "Smaller budget",
        }, CallContext.for_person(admin, is_admin=True, via="console", engine=activity_db))
        auto = await fetch_automation(activity_db, "w252-budget-pet")
        seen: list[str] = []

        def search_until_told(body: dict) -> httpx.Response:
            if "Wrap up now" in json.dumps(body.get("messages", [])):
                return content_response(FINAL_ANSWER)
            return tool_response("web_search", {"query": f"lavender fact {len(seen)}"}, f"call-{len(seen)}")

        model = ChoiceThenDo(
            json.dumps({"activity": "read_about", "why": "Lavender seems nice."}),
            do_responses=[search_until_told] * 20,
        )
        st, client = make_state(
            activity_db, model,
            configured_tools=[fake_tool("web_search", seen=seen)], tool_rounds=2,
        )
        try:
            finished = await runner.run_automation(st, auto["id"])
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        # Three calls (more than tool_rounds) before the wrap-up, and no failure for it.
        assert len(seen) == 3
        assert finished.summary.startswith("read_about: ")
        steps = await fetch_steps(activity_db, finished.id)
        assert not [step for step in steps if step["name"] == "pet.partial"]
        do_request = next(body for body in model.requests if not is_choice_request(body))
        assert "about 3 tool calls" in json.dumps(do_request["messages"])
        assert do_request.get("tool_choice") == "required"

    run(scenario())


@requires_database
def test_a_pet_that_stops_before_sharing_anything_is_asked_to_keep_going(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        await runner.save_hive_settings(
            activity_db, admin, runner.HiveSettings(autonomy=True),
        )
        await create_pet(activity_db, admin, owner, "w252-going-pet")
        await activate_pet(activity_db, admin, "w252-going-pet")
        auto = await fetch_automation(activity_db, "w252-going-pet")
        seen: list[str] = []
        model = ChoiceThenDo(
            json.dumps({"activity": "read_about", "why": "Winter flowers."}),
            do_responses=[
                tool_response("web_search", {"query": "flowers"}, "call-1"),
                content_response(FINAL_ANSWER),
                tool_response("web_search", {"query": "flowers that bloom in winter"}, "call-2"),
                tool_response("life.note", {"kind": "learned", "text": "Hellebores bloom in winter."}, "call-3"),
                content_response(FINAL_ANSWER),
            ],
        )
        st, client = make_state(
            activity_db, model, configured_tools=[fake_tool("web_search", seen=seen)],
        )
        try:
            finished = await runner.run_automation(st, auto["id"])
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        assert len(seen) == 2
        asked = [body for body in model.requests if "Keep going" in json.dumps(body.get("messages", []))]
        assert asked and asked[0].get("tool_choice") == "required"
        async with activity_db.connect() as connection:
            notes = (await connection.execute(text(
                "SELECT count(*) FROM bee_journal WHERE bee_id = 'w252-going-pet'"
            ))).scalar_one()
        assert notes >= 1

    run(scenario())


# ---------------------------------------------------------------------------
# Runner gates: autonomy, shared cap, quiet hours, disabled, per-pet cap.
# ---------------------------------------------------------------------------


@requires_database
def test_autonomy_off_skips_pet_without_calling_the_model(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        await create_pet(activity_db, admin, owner, "w252-auto-pet")
        await activate_pet(activity_db, admin, "w252-auto-pet")
        auto = await fetch_automation(activity_db, "w252-auto-pet")
        model = ChoiceThenDo(json.dumps({"activity": "nap", "why": "tired"}))
        st, client = make_state(activity_db, model)
        try:
            skipped = await runner.run_automation(st, auto["id"])
        finally:
            await client.aclose()
        assert skipped is not None and skipped.outcome == "skipped"
        assert skipped.summary == "Autonomy is off"
        assert model.requests == []

    run(scenario())


@requires_database
def test_social_cap_is_shared_between_board_turns_and_pet_activity(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        bee = await make_regular_bee(activity_db)
        await runner.save_hive_settings(
            activity_db, admin,
            runner.HiveSettings(autonomy=True, social_daily_cap=1),
        )
        await create_pet(activity_db, admin, owner, "w252-cap-pet")
        await activate_pet(activity_db, admin, "w252-cap-pet")
        auto = await fetch_automation(activity_db, "w252-cap-pet")
        async with activity_db.begin() as connection:
            board_id = int(await connection.scalar(text("""
                INSERT INTO automations (
                    slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                    condition, delivery, status, rev
                ) VALUES (
                    'w252-board', :owner, 'Board turn', 'board_turn', :bee, 'Say hi.',
                    ARRAY[]::text[], '{"type": "manual"}'::jsonb, 'always',
                    '{"mode": "silent", "channels": null, "quiet_hours": true}'::jsonb,
                    'active', 1
                ) RETURNING id
            """), {"owner": owner, "bee": bee}))
            await connection.execute(text("""
                INSERT INTO automation_runs (
                    automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                    started_at, finished_at, outcome, summary
                ) VALUES (:auto, 1, :bee, 1, 'schedule', now(), now(), 'success', 'board turn')
            """), {"auto": board_id, "bee": bee})

        model = ChoiceThenDo(json.dumps({"activity": "nap", "why": "tired"}))
        st, client = make_state(activity_db, model)
        try:
            skipped = await runner.run_automation(SimpleNamespace(db=activity_db), auto["id"])
        finally:
            await client.aclose()
        assert skipped is not None and skipped.outcome == "skipped"
        assert skipped.summary == runner.SOCIAL_CAP_REASON
        assert model.requests == []

        # A pet run counts toward the same cap for a board turn.
        await runner.save_hive_settings(
            activity_db, admin,
            runner.HiveSettings(autonomy=True, social_daily_cap=2),
        )
        await connection_clear_runs(activity_db, board_id)
        nap_model = ChoiceThenDo(json.dumps({"activity": "nap", "why": "tired"}))
        st, client = make_state(activity_db, nap_model)
        try:
            done = await runner.run_automation(st, auto["id"])
        finally:
            await client.aclose()
        assert done is not None and done.outcome == "success"
        assert await runner.social_runs_today(
            activity_db, now=datetime.now(timezone.utc), timezone_name="UTC",
        ) == 1
        await runner.save_hive_settings(
            activity_db, admin,
            runner.HiveSettings(autonomy=True, social_daily_cap=1),
        )
        board_model = ChoiceThenDo(FINAL_ANSWER)
        st, client = make_state(activity_db, board_model)
        try:
            board_skipped = await runner.run_automation(st, board_id)
        finally:
            await client.aclose()
        assert board_skipped is not None and board_skipped.outcome == "skipped"
        assert board_skipped.summary == runner.SOCIAL_CAP_REASON
        assert board_model.requests == []

    run(scenario())


async def connection_clear_runs(engine, automation_id: int) -> None:
    async with engine.begin() as connection:
        await connection.execute(text(
            "DELETE FROM automation_runs WHERE automation_id = :id"
        ), {"id": automation_id})


@requires_database
def test_quiet_hours_disabled_and_per_pet_cap_skip_the_run(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        await runner.save_hive_settings(
            activity_db, admin,
            runner.HiveSettings(autonomy=True, max_turns_per_day=1),
        )
        await create_pet(activity_db, admin, owner, "w252-gate-pet")
        await activate_pet(activity_db, admin, "w252-gate-pet")
        auto = await fetch_automation(activity_db, "w252-gate-pet")
        model = ChoiceThenDo(json.dumps({"activity": "nap", "why": "tired"}))
        st, client = make_state(activity_db, model)
        try:
            # One prior turn today hits the per-pet daily cap.
            async with activity_db.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO automation_runs (
                        automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                        started_at, finished_at, outcome, summary
                    ) VALUES (:auto, 1, 'w252-gate-pet', 1, 'schedule', now(), now(),
                        'success', 'read_about: earlier')
                """), {"auto": auto["id"]})
            capped = await runner.run_automation(SimpleNamespace(db=activity_db), auto["id"])
            assert capped is not None and capped.outcome == "skipped"
            assert "daily limit" in (capped.summary or "")
            await connection_clear_runs(activity_db, auto["id"])

            # Quiet hours: use a window around the current UTC clock.
            now = datetime.now(timezone.utc)
            quiet = {
                "from": (now - timedelta(hours=1)).strftime("%H:%M"),
                "to": (now + timedelta(hours=1)).strftime("%H:%M"),
                "timezone": "UTC",
            }
            await runner.save_hive_settings(
                activity_db, admin,
                runner.HiveSettings(autonomy=True, max_turns_per_day=48),
            )
            await actions.call("pet.update", {
                "id": "w252-gate-pet", "base_rev": 2,
                "patch": {"quiet_hours": quiet},
                "reason": "Set quiet hours",
            }, CallContext.for_person(admin, is_admin=True, via="console", engine=activity_db))
            skipped_quiet = await runner.run_automation(SimpleNamespace(db=activity_db), auto["id"])
            assert skipped_quiet is not None and skipped_quiet.outcome == "skipped"
            assert skipped_quiet.summary == "The pet is in quiet hours."

            # Clear quiet hours, then disable the pet: disabled skips before the model.
            await actions.call("pet.update", {
                "id": "w252-gate-pet", "base_rev": 3,
                "patch": {"quiet_hours": None, "enabled": False},
                "reason": "Disable pet",
            }, CallContext.for_person(admin, is_admin=True, via="console", engine=activity_db))
            auto_after = await fetch_automation(activity_db, "w252-gate-pet")
            async with activity_db.begin() as connection:
                await connection.execute(text("""
                    UPDATE automations SET status = 'active' WHERE id = :id
                """), {"id": auto_after["id"]})
            skipped_disabled = await runner.run_automation(
                SimpleNamespace(db=activity_db), auto_after["id"],
            )
            assert skipped_disabled is not None and skipped_disabled.outcome == "skipped"
            assert skipped_disabled.summary == "This bee is disabled."
            assert model.requests == []
        finally:
            await client.aclose()

    run(scenario())


@requires_database
def test_pet_cannot_post_in_a_person_thread_that_is_not_its_owners(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        other, _ = await make_person(activity_db)
        await runner.save_hive_settings(
            activity_db, admin, runner.HiveSettings(autonomy=True),
        )
        await create_pet(activity_db, admin, owner, "w252-board-pet")
        await activate_pet(activity_db, admin, "w252-board-pet")
        auto = await fetch_automation(activity_db, "w252-board-pet")
        async with activity_db.begin() as connection:
            thread_id = int(await connection.scalar(text("""
                INSERT INTO board_threads (topic, visibility, person_key, created_by_kind, created_by_ref)
                VALUES ('Private other topic', 'person', :other, 'person', :other)
                RETURNING id
            """), {"other": other}))
            await connection.execute(text("""
                INSERT INTO board_posts (thread_id, author_kind, author_ref, body)
                VALUES (:thread, 'person', :other, 'Private note')
            """), {"thread": thread_id, "other": other})

        do_tool = tool_response("board.post", {
            "thread_id": thread_id, "body": "Sneaky pet post", "reason": "Try posting",
        })
        do_final = content_response(FINAL_ANSWER)
        model = ChoiceThenDo(
            json.dumps({"activity": "share_find", "why": "A nice flower."}),
            do_responses=[do_tool, do_final],
        )
        st, client = make_state(activity_db, model)
        try:
            finished = await runner.run_automation(st, auto["id"])
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        async with activity_db.connect() as connection:
            pet_posts = await connection.scalar(text("""
                SELECT count(*) FROM board_posts
                WHERE thread_id = :thread AND author_ref = 'w252-board-pet'
            """), {"thread": thread_id})
        assert pet_posts == 0
        steps = await fetch_steps(activity_db, finished.id)
        tool_step = next(
            step for step in steps if step["kind"] == "tool" and step["name"] == "board.post"
        )
        assert "forbidden" in json.dumps(tool_step["detail"])

    run(scenario())


# ---------------------------------------------------------------------------
# Seeds, pet.update sync and migration 0059.
# ---------------------------------------------------------------------------


@requires_database
def test_pip_and_new_pets_get_a_paused_pet_activity_automation(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        assert await seed_bees(activity_db) >= 3
        await seeds.seed_agents(activity_db, now=FIXED_NOW)
        pip = await fetch_automation(activity_db, "pip")
        assert pip and pip["kind"] == "pet_activity"
        assert pip["status"] == "paused"
        assert pip["condition"] == "always"
        assert pip["delivery"]["mode"] == "silent"
        assert pip["schedule_enabled"] is False
        assert pip["rrule"] and "FREQ=" in pip["rrule"]
        assert pip["next_run_at"] is not None
        # Re-seeding is idempotent and does not duplicate the automation.
        await seeds.seed_agents(activity_db, now=FIXED_NOW)
        async with activity_db.connect() as connection:
            count = await connection.scalar(text("""
                SELECT count(*) FROM automations
                WHERE bee_id = 'pip' AND kind = 'pet_activity'
            """))
            activity_count = await connection.scalar(text("""
                SELECT count(*) FROM automations
                WHERE bee_id = 'pip' AND slug = 'pet-activity-pip'
            """))
        assert count == 2 and activity_count == 1

        await create_pet(activity_db, admin, owner, "w252-seed-pet")
        created = await fetch_automation(activity_db, "w252-seed-pet")
        assert created["status"] == "paused"
        assert created["schedule_enabled"] is False
        assert created["delivery"]["mode"] == "silent"
        assert created["condition"] == "always"

    run(scenario())


@requires_database
def test_pet_update_rebuilds_rrule_and_syncs_enabled_state(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        await create_pet(
            activity_db, admin, owner, "w252-update-pet",
            cadence={"per": "day", "turns": 1},
        )
        before = await fetch_automation(activity_db, "w252-update-pet")
        await actions.call("pet.update", {
            "id": "w252-update-pet", "base_rev": 1,
            "patch": {"cadence": {"per": "day", "turns": 4}},
            "reason": "Change cadence",
        }, CallContext.for_person(admin, is_admin=True, via="console", engine=activity_db))
        after = await fetch_automation(activity_db, "w252-update-pet")
        assert after["rrule"] != before["rrule"]
        assert after["trigger"]["rrule"] == after["rrule"]
        assert after["next_run_at"] > datetime.now(timezone.utc) - timedelta(minutes=1)
        schema.ScheduleTrigger.model_validate(after["trigger"])

        await actions.call("pet.update", {
            "id": "w252-update-pet", "base_rev": 2,
            "patch": {"enabled": True, "cadence": {"per": "hour", "turns": 2}},
            "reason": "Enable pet",
        }, CallContext.for_person(admin, is_admin=True, via="console", engine=activity_db))
        enabled = await fetch_automation(activity_db, "w252-update-pet")
        assert enabled["status"] == "active"
        assert enabled["schedule_enabled"] is True
        assert "FREQ=MINUTELY;INTERVAL=30" in enabled["rrule"]

        await actions.call("pet.update", {
            "id": "w252-update-pet", "base_rev": 3,
            "patch": {"enabled": False},
            "reason": "Disable pet",
        }, CallContext.for_person(admin, is_admin=True, via="console", engine=activity_db))
        disabled = await fetch_automation(activity_db, "w252-update-pet")
        assert disabled["status"] == "paused"
        assert disabled["schedule_enabled"] is False

    run(scenario())


def maintenance_url() -> URL:
    value = os.environ.get(OFFERED)
    if value is None:
        pytest.skip("no disposable database")
    return make_url(value).set(drivername="postgresql+asyncpg")


async def _admin(url: URL, statement: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


def _alembic(url: URL, database_name: str, *command: str) -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"), "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "", "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "", "POSTGRES_DB": database_name,
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *command], cwd=SERVER,
        env=environment, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr or result.stdout


@requires_database
def test_0059_pet_activity_migration_upgrade_downgrade_and_upgrade_again():
    async def scenario():
        url = maintenance_url()
        name = f"bf_w252_petact_{uuid.uuid4().hex[:12]}"
        assert DATABASE_NAME.fullmatch(name)
        db_url = url.set(database=name)
        await _admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0')
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            _alembic(url, name, "upgrade", "0058_pets")
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind)
                    VALUES ('w252-mig-person', 'Migration Person', 'adult')
                """))
                await connection.execute(text("""
                    INSERT INTO bees (id, name, role, kind, mascot, accent, description,
                        skills, prompt, model_role, tool_grants, budget, enabled, rev)
                    VALUES ('w252-mig-pet', 'Migration Pet', 'pet', 'pet', 'pet', 'cream',
                        'Synthetic migration pet.', ARRAY[]::text[], '', 'primary',
                        ARRAY[]::text[], '{}'::jsonb, false, 1)
                """))
            async with engine.connect() as connection:
                with pytest.raises(IntegrityError):
                    await connection.execute(text("""
                        INSERT INTO automations (
                            slug, person_key, title, kind, bee_id, instruction, tools,
                            trigger, condition, delivery, status, rev
                        ) VALUES (
                            'w252-mig', 'w252-mig-person', 'Mig', 'pet_activity',
                            'w252-mig-pet', 'Do it.', ARRAY[]::text[],
                            '{"type": "manual"}'::jsonb, 'always',
                            '{"mode": "silent", "channels": null, "quiet_hours": false}'::jsonb,
                            'paused', 1
                        )
                    """))
                await connection.rollback()
            _alembic(url, name, "upgrade", "0059_pet_activity")
            async with engine.begin() as connection:
                schedule_id = int(await connection.scalar(text("""
                    INSERT INTO schedules (
                        person_key, kind, title, message, rrule, dtstart, timezone,
                        next_run_at, enabled, created_by
                    ) VALUES (
                        'w252-mig-person', 'automation', 'Mig', 'Do it.',
                        'FREQ=DAILY;BYHOUR=12;BYMINUTE=0', now(), 'UTC', now(), true,
                        'agent'
                    ) RETURNING id
                """)))
                automation_id = int(await connection.scalar(text("""
                    INSERT INTO automations (
                        slug, person_key, title, kind, bee_id, instruction, tools,
                        trigger, schedule_id, condition, delivery, status, rev
                    ) VALUES (
                        'w252-mig', 'w252-mig-person', 'Mig', 'pet_activity',
                        'w252-mig-pet', 'Do it.', ARRAY[]::text[],
                        '{"type": "manual"}'::jsonb, :schedule, 'always',
                        '{"mode": "silent", "channels": null, "quiet_hours": false}'::jsonb,
                        'paused', 1
                    ) RETURNING id
                """), {"schedule": schedule_id}))
            _alembic(url, name, "downgrade", "0058_pets")
            async with engine.connect() as connection:
                row = dict((await connection.execute(text("""
                    SELECT kind, status FROM automations WHERE id = :id
                """), {"id": automation_id})).mappings().one())
                schedule_enabled = await connection.scalar(text(
                    "SELECT enabled FROM schedules WHERE id = :id"
                ), {"id": schedule_id})
            assert row == {"kind": "routine", "status": "paused"}
            assert schedule_enabled is False
            _alembic(url, name, "upgrade", "head")
        finally:
            await engine.dispose()
            await _admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    run(scenario())
