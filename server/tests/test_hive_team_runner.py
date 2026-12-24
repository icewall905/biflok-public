"""W2-42 team runner tests: protocols, read-only tools, stops, dissent and delivery.

Every fixture is synthetic. Model calls run through ``httpx.MockTransport`` scripted per
member by the bee marker in the system prompt; verifier calls are routed by the
"Does the answer address" marker. No live Home Assistant, Matrix, notification, GitHub,
registry, web or model call is made.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from biflok.config import Backend, Settings
from biflok.hive import actions, runner, team_runner, teams
from biflok.hive.context import CallContext
from biflok.hive.revisions import Author
from biflok.tools.execution import Approvals

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    database,
    hive_db,
    requires_database,
    run,
)


@pytest.fixture
def team_db(hive_db):
    async def clean():
        async with hive_db.begin() as connection:
            await connection.execute(text(
                "DELETE FROM jobs WHERE owner LIKE 'team-person-%'"
            ))
            await connection.execute(text(
                "DELETE FROM people WHERE key LIKE 'team-person-%'"
            ))
            await connection.execute(text(
                "DELETE FROM bees WHERE id LIKE 'team-bee-%'"
            ))
            await connection.execute(text(
                "DELETE FROM board_threads WHERE created_by_kind = 'team'"
            ))

    run(clean())
    yield hive_db
    run(clean())


# ---------------------------------------------------------------------------
# Pure tool selection.
# ---------------------------------------------------------------------------


def test_select_tools_team_adds_read_allowlist_and_strips_writes():
    available = {
        "web_search": "read",
        "web.fetch": "read",
        "research.get": "read",
        "board.read": "read",
        "board.post": "write",
        "hive.automation.create": "write",
        "hive.bee.create": "write",
        "fixture.read": "read",
        "fixture.write": "write",
        "life.note": "write",
    }
    selection = runner.select_tools(
        ["hive.*", "board.*", "fixture.*", "life.*"], [], available,
        automation_kind="team",
    )
    # G17 strips every household write; life.note (the member's own journal) stays.
    assert selection.effective == [
        "web_search", "web.fetch", "research.get", "board.read", "fixture.read", "life.note",
    ]
    assert "life.note" not in selection.rejected
    for write_tool in (
        "board.post", "hive.automation.create", "hive.bee.create", "fixture.write",
    ):
        assert write_tool not in selection.effective
        assert write_tool in selection.rejected
    assert selection.automation_tools == []


# ---------------------------------------------------------------------------
# Fixtures and scripted model.
# ---------------------------------------------------------------------------


BEES = {
    "a": ("team-bee-a", "Alpha", "MARKER-ALPHA"),
    "b": ("team-bee-b", "Beta", "MARKER-BETA"),
    "c": ("team-bee-c", "Gamma", "MARKER-GAMMA"),
}

MEMBERS = {
    "debate": [
        {"bee_id": "team-bee-a", "role": "side_a", "stance": "Argue for the proposal"},
        {"bee_id": "team-bee-b", "role": "side_b", "stance": "Argue against the proposal"},
        {"bee_id": "team-bee-c", "role": "judge", "stance": "Weigh both sides"},
    ],
    "red_team": [
        {"bee_id": "team-bee-a", "role": "author", "stance": "Draft the plan"},
        {"bee_id": "team-bee-b", "role": "critic", "stance": "Find flaws"},
    ],
    "parallel_reconcile": [
        {"bee_id": "team-bee-a", "role": "member", "stance": "Analyse the first angle"},
        {"bee_id": "team-bee-b", "role": "member", "stance": "Analyse the second angle"},
        {"bee_id": "team-bee-c", "role": "reconciler", "stance": "Combine the answers"},
    ],
    "review_board": [
        {"bee_id": "team-bee-a", "role": "author", "stance": "Write the proposal"},
        {"bee_id": "team-bee-b", "role": "reviewer", "stance": "Review correctness"},
        {"bee_id": "team-bee-c", "role": "reviewer", "stance": "Review safety"},
    ],
}


def completion(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{
        "message": {"content": content}, "finish_reason": "stop",
    }]})


def watch(text_value: str) -> str:
    return json.dumps({
        "status": text_value, "key_facts": {}, "notify": False, "message": text_value,
    })


def final(answer: str, dissent: str = "") -> str:
    return json.dumps({"answer": answer, "dissent": dissent})


class RouterModel:
    """Script model responses per bee marker and verifier answer per prompt."""

    def __init__(self, scripts: dict[str, list[str]], *, verifier=None, hook=None):
        self.scripts = {key: list(value) for key, value in scripts.items()}
        self.verifier = verifier or (lambda _text: "yes")
        self.hook = hook
        self.requests: list[dict] = []
        self.by_marker: dict[str, list[dict]] = {}
        self.member_calls = 0
        self.verifier_calls = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        messages = body.get("messages", [])
        system = "\n".join(
            str(message.get("content") or "")
            for message in messages if message.get("role") == "system"
        )
        user = "\n".join(
            str(message.get("content") or "")
            for message in messages if message.get("role") == "user"
        )
        if "Does the answer address" in user:
            self.verifier_calls += 1
            content = self.verifier(user)
            if self.hook is not None:
                await self.hook({
                    "kind": "verifier", "index": self.verifier_calls,
                    "user": user, "body": body,
                })
            return completion(content)
        marker = next((key for key in self.scripts if key in system), None)
        assert marker is not None, f"No member marker in system prompt: {system[:200]}"
        script = self.scripts[marker]
        assert script, f"No scripted response left for {marker}"
        content = script.pop(0)
        self.member_calls += 1
        self.by_marker.setdefault(marker, []).append(body)
        if self.hook is not None:
            await self.hook({
                "kind": "member", "marker": marker, "index": self.member_calls,
                "body": body, "system": system, "user": user,
            })
        return completion(content)


def model_for(
    scripts: dict[str, list[str]], *, verifier=None, hook=None,
) -> RouterModel:
    return RouterModel(scripts, verifier=verifier, hook=hook)


def fixture_state(engine, model, *, configured_tools=()):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(model), base_url="http://fixture.test",
    )
    state = SimpleNamespace(
        client=client,
        settings=Settings(
            api_key="fixture",
            primary=Backend(url="http://model.test/v1", model="fixture"),
            tool_rounds=3,
        ),
        approvals=Approvals(b"fixture-key"),
        configured_tools=list(configured_tools),
        db=engine,
        bridge=None,
    )
    return state, client


async def make_person(engine) -> str:
    key = f"team-person-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone, enabled)
            VALUES (:key, 'Team fixture', 'adult', 'UTC', true)
        """), {"key": key})
    return key


async def make_bees(engine, grants: dict[str, list[str]] | None = None) -> None:
    grants = grants or {}
    async with engine.begin() as connection:
        for short, (bee_id, name, marker) in BEES.items():
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, mascot, accent, description, skills,
                    prompt, model_role, tool_grants, budget, enabled, rev)
                VALUES (:id, :name, 'worker', 'worker', 'honey', 'Synthetic team bee.',
                    ARRAY[]::text[], :prompt, 'primary', CAST(:grants AS text[]),
                    '{}'::jsonb, true, 1)
            """), {
                "id": bee_id, "name": name, "prompt": marker,
                "grants": list(grants.get(short, [])),
            })


async def make_team(
    engine, person: str, protocol: str, *,
    rounds: int = 2, budget: dict | None = None,
    members: list[dict] | None = None,
) -> str:
    team_id = f"team-{protocol.replace('_', '-')}-{uuid4().hex[:6]}"
    definition = {
        "id": team_id,
        "name": f"Synthetic {protocol}",
        "description": "A synthetic test team.",
        "protocol": protocol,
        "members": members or MEMBERS[protocol],
        "rounds": rounds,
        "budget": budget or {"model_calls": 24, "seconds": 600},
        "owner_person": person,
    }
    await teams.create_team(
        engine, definition, author=Author("person", person), via="console",
    )
    return team_id


async def start_run(engine, team_id: str, person: str, question: str) -> dict:
    return await teams.create_team_run(engine, team_id, person, question)


async def fetch_posts(engine, thread_id: int) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, thread_id, author_kind, author_ref, body, run_id
            FROM board_posts WHERE thread_id = :id ORDER BY id
        """), {"id": int(thread_id)})
        return [dict(row) for row in rows.mappings()]


async def fetch_thread(engine, thread_id: int) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT id, topic, visibility, person_key, created_by_kind, created_by_ref
            FROM board_threads WHERE id = :id
        """), {"id": int(thread_id)})).mappings().one()
        return dict(row)


async def fetch_runs(engine, team_run_id: int) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                   outcome, summary, team_run_id, trace_turn_id, finished_at
            FROM automation_runs WHERE team_run_id = :id ORDER BY id
        """), {"id": int(team_run_id)})
        return [dict(row) for row in rows.mappings()]


async def fetch_automation(engine, automation_id: int) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT id, slug, person_key, title, kind, bee_id, instruction, tools,
                   trigger, condition, delivery, status, rev
            FROM automations WHERE id = :id
        """), {"id": int(automation_id)})).mappings().one()
        return dict(row)


async def fetch_jobs(engine, owner: str) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, idempotency_key, message, status, delivered_at
            FROM jobs WHERE owner = :owner ORDER BY id
        """), {"owner": owner})
        return [dict(row) for row in rows.mappings()]


async def fetch_team_run(engine, run_id: int) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT id, team_id, team_rev, person_key, question, status, round, thread_id,
                   answer, dissent, stats, finished_at
            FROM team_runs WHERE id = :id
        """), {"id": int(run_id)})).mappings().one()
        return dict(row)


def run_events():
    events: list[dict] = []

    async def fake_publish(engine, kind, data, *, person_key=None):
        events.append({"kind": kind, "data": data, "person_key": person_key})

    return events, fake_publish


async def run_with_model(engine, team_run_id: int, model: RouterModel, events=None):
    state, client = fixture_state(engine, model)
    events_list, fake_publish = events or run_events()
    with patch.object(team_runner.hive_events, "publish", fake_publish):
        try:
            row = await team_runner.run_team(state, int(team_run_id))
        finally:
            await client.aclose()
    return row, events_list


def assert_stance_lines(model: RouterModel, members: list[dict]) -> None:
    by_bee_role = {}
    for member in members:
        short = {"team-bee-a": "MARKER-ALPHA", "team-bee-b": "MARKER-BETA",
                 "team-bee-c": "MARKER-GAMMA"}[member["bee_id"]]
        by_bee_role.setdefault(short, []).append(member)
    for marker, requests in model.by_marker.items():
        for request in requests:
            system = "\n".join(
                str(message.get("content") or "")
                for message in request["messages"] if message.get("role") == "system"
            )
            line = "In this team you are "
            assert line in system
            matching = [
                member for member in by_bee_role[marker]
                if f"In this team you are {member['role']}. Your stance: {member['stance']}."
                in system
            ]
            assert matching, system


# ---------------------------------------------------------------------------
# Protocol order and context.
# ---------------------------------------------------------------------------


def test_debate_protocol_post_order_and_context(team_db):
    run(_debate_scenario(team_db))


async def _debate_scenario(engine):
    person = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(engine, person, "debate", rounds=2)
    created = await start_run(engine, team_id, person, "Should we buy the robot?")
    model = model_for({
        "MARKER-ALPHA": [watch("alpha r1"), watch("alpha r2 rebuttal")],
        "MARKER-BETA": [watch("beta r1"), watch("beta r2 rebuttal")],
        "MARKER-GAMMA": [final("judge answer")],
    })
    row, events = await run_with_model(engine, created["id"], model)
    assert row["status"] == "done"
    assert row["answer"] == "judge answer"
    assert row["round"] == 2
    posts = await fetch_posts(engine, row["thread_id"])
    assert [post["author_ref"] for post in posts] == [
        "team-bee-a", "team-bee-b", "team-bee-a", "team-bee-b", "team-bee-c",
    ]
    assert [post["body"] for post in posts] == [
        "alpha r1", "beta r1", "alpha r2 rebuttal", "beta r2 rebuttal", "judge answer",
    ]
    assert all(post["author_kind"] == "bee" for post in posts)
    assert_stance_lines(model, MEMBERS["debate"])
    beta_first = model.by_marker["MARKER-BETA"][0]
    beta_user = "\n".join(
        str(message.get("content") or "") for message in beta_first["messages"]
        if message.get("role") == "user"
    )
    assert "(from Alpha, side_a): alpha r1" in beta_user
    alpha_second = model.by_marker["MARKER-ALPHA"][1]
    alpha_user = "\n".join(
        str(message.get("content") or "") for message in alpha_second["messages"]
        if message.get("role") == "user"
    )
    assert "(from Beta, side_b): beta r1" in alpha_user
    assert "Rebut the other side's latest post" in alpha_user
    judge_user = "\n".join(
        str(message.get("content") or "") for message in model.by_marker["MARKER-GAMMA"][0]["messages"]
        if message.get("role") == "user"
    )
    for body in ("alpha r1", "beta r1", "alpha r2 rebuttal", "beta r2 rebuttal"):
        assert body in judge_user
    # Thread, runs, events and delivery.
    thread = await fetch_thread(engine, row["thread_id"])
    assert thread["visibility"] == "person"
    assert thread["person_key"] == person
    assert thread["created_by_kind"] == "team"
    assert thread["created_by_ref"] == team_id
    runs = await fetch_runs(engine, row["id"])
    assert len(runs) == 6
    parent = runs[0]
    assert parent["trigger_kind"] == "team"
    assert parent["bee_id"] == "team-bee-c"
    assert parent["outcome"] == "success"
    assert parent["summary"] == "judge answer"
    assert parent["finished_at"] is not None
    children = runs[1:]
    assert [child["bee_id"] for child in children] == [
        "team-bee-a", "team-bee-b", "team-bee-a", "team-bee-b", "team-bee-c",
    ]
    assert all(child["trigger_kind"] == "team" for child in children)
    assert all(child["automation_id"] == parent["automation_id"] for child in children)
    assert all(child["outcome"] == "success" for child in children)
    assert [post["run_id"] for post in posts] == [child["id"] for child in children]
    automation = await fetch_automation(engine, parent["automation_id"])
    assert automation["status"] == "done"
    assert automation["slug"].startswith("team-")
    assert automation["person_key"] == person
    assert automation["kind"] == "custom"
    assert row["stats"]["posts"] == 5
    assert row["stats"]["model_calls"] == 7
    assert model.verifier_calls == 2
    round_events = [event for event in events if event["kind"] == "team.round"]
    assert {event["data"]["round"] for event in round_events} == {1, 2}
    assert all(event["person_key"] == person for event in round_events)
    assert all(event["data"]["team_run_id"] == row["id"] for event in round_events)
    jobs = await fetch_jobs(engine, person)
    assert len(jobs) == 1
    assert jobs[0]["status"] == "delivered"
    assert "judge answer" in jobs[0]["message"]
    assert f"/#/hive/board/{row['thread_id']}" in jobs[0]["message"]
    assert "Dissent:" not in jobs[0]["message"]
    # Each member's turn lives on in its own history, and its next turn remembers it.
    async with engine.connect() as connection:
        notes = (await connection.execute(text("""
            SELECT bee_id, kind, text FROM bee_journal
            WHERE bee_id LIKE 'team-bee-%' ORDER BY id
        """))).mappings().all()
    assert [(note["bee_id"], note["kind"]) for note in notes] == [
        ("team-bee-a", "considered"), ("team-bee-b", "considered"),
        ("team-bee-a", "considered"), ("team-bee-b", "considered"),
        ("team-bee-c", "decided"),
    ]
    assert 'on "Should we buy the robot?" (round 1) I argued as side_a: alpha r1' in notes[0]["text"]
    alpha_system = "\n".join(
        str(message.get("content") or "") for message in alpha_second["messages"]
        if message.get("role") == "system"
    )
    assert "considered: In team" in alpha_system and "alpha r1" in alpha_system


def test_red_team_protocol_post_order(team_db):
    run(_red_team_scenario(team_db))


async def _red_team_scenario(engine):
    person = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(engine, person, "red_team", rounds=2)
    created = await start_run(engine, team_id, person, "Review this config change.")
    model = model_for({
        "MARKER-ALPHA": [
            watch("draft 1"), watch("revise 1"), final("final answer"),
        ],
        "MARKER-BETA": [watch("critique 1"), watch("critique 2")],
    })
    row, _events = await run_with_model(engine, created["id"], model)
    assert row["status"] == "done"
    assert row["answer"] == "final answer"
    posts = await fetch_posts(engine, row["thread_id"])
    assert [post["author_ref"] for post in posts] == [
        "team-bee-a", "team-bee-b", "team-bee-a", "team-bee-b", "team-bee-a",
    ]
    assert [post["body"] for post in posts] == [
        "draft 1", "critique 1", "revise 1", "critique 2", "final answer",
    ]
    assert_stance_lines(model, MEMBERS["red_team"])
    critic_second = model.by_marker["MARKER-BETA"][1]
    critic_user = "\n".join(
        str(message.get("content") or "") for message in critic_second["messages"]
        if message.get("role") == "user"
    )
    assert "(from Alpha, author): revise 1" in critic_user
    assert model.verifier_calls == 1
    runs = await fetch_runs(engine, row["id"])
    assert len(runs) == 6
    assert runs[0]["outcome"] == "success"


def test_parallel_reconcile_protocol_post_order(team_db):
    run(_parallel_reconcile_scenario(team_db))


async def _parallel_reconcile_scenario(engine):
    person = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(engine, person, "parallel_reconcile", rounds=2)
    created = await start_run(engine, team_id, person, "How should we schedule this?")
    model = model_for({
        "MARKER-ALPHA": [watch("angle a")],
        "MARKER-BETA": [watch("angle b")],
        "MARKER-GAMMA": [final("merged answer")],
    })
    row, _events = await run_with_model(engine, created["id"], model)
    assert row["status"] == "done"
    assert row["answer"] == "merged answer"
    posts = await fetch_posts(engine, row["thread_id"])
    assert [post["author_ref"] for post in posts] == [
        "team-bee-a", "team-bee-b", "team-bee-c",
    ]
    assert [post["body"] for post in posts] == ["angle a", "angle b", "merged answer"]
    assert_stance_lines(model, MEMBERS["parallel_reconcile"])
    beta_user = "\n".join(
        str(message.get("content") or "") for message in model.by_marker["MARKER-BETA"][0]["messages"]
        if message.get("role") == "user"
    )
    assert "(from Alpha, member)" not in beta_user
    assert "angle a" not in beta_user
    reconciler_user = "\n".join(
        str(message.get("content") or "") for message in model.by_marker["MARKER-GAMMA"][0]["messages"]
        if message.get("role") == "user"
    )
    assert "(from Alpha, member): angle a" in reconciler_user
    assert "(from Beta, member): angle b" in reconciler_user
    assert model.verifier_calls == 2


def test_review_board_protocol_post_order(team_db):
    run(_review_board_scenario(team_db))


async def _review_board_scenario(engine):
    person = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(engine, person, "review_board", rounds=2)
    created = await start_run(engine, team_id, person, "Approve the new routine?")
    model = model_for({
        "MARKER-ALPHA": [watch("proposal"), final("revised proposal")],
        "MARKER-BETA": [watch("Verdict: approve\nchecklist b")],
        "MARKER-GAMMA": [watch("Verdict: concerns\nchecklist c")],
    })
    row, _events = await run_with_model(engine, created["id"], model)
    assert row["status"] == "done"
    assert row["answer"] == "revised proposal"
    posts = await fetch_posts(engine, row["thread_id"])
    assert [post["author_ref"] for post in posts] == [
        "team-bee-a", "team-bee-b", "team-bee-c", "team-bee-a",
    ]
    assert [post["body"] for post in posts] == [
        "proposal", "Verdict: approve\nchecklist b",
        "Verdict: concerns\nchecklist c", "revised proposal",
    ]
    assert_stance_lines(model, MEMBERS["review_board"])
    final_user = "\n".join(
        str(message.get("content") or "") for message in model.by_marker["MARKER-ALPHA"][1]["messages"]
        if message.get("role") == "user"
    )
    assert "(from Beta, reviewer): Verdict: approve" in final_user
    assert "(from Gamma, reviewer): Verdict: concerns" in final_user
    assert model.verifier_calls == 2


def test_member_posts_its_message_not_its_status_label(team_db):
    run(_member_message_scenario(team_db))


async def _member_message_scenario(engine):
    person = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(engine, person, "review_board", rounds=2)
    created = await start_run(engine, team_id, person, "Approve the new routine?")
    labelled = json.dumps({
        "status": "concerns", "key_facts": {}, "notify": False,
        "message": "Verdict: concerns\nThe plan has no timebox.",
    })
    model = model_for({
        "MARKER-ALPHA": [watch("proposal"), final("revised proposal")],
        "MARKER-BETA": [labelled],
        "MARKER-GAMMA": [watch("Verdict: approve\nchecklist c")],
    })
    row, _events = await run_with_model(engine, created["id"], model)
    posts = await fetch_posts(engine, row["thread_id"])
    assert posts[1]["body"] == "Verdict: concerns\nThe plan has no timebox."


def test_raw_text_answers_get_a_larger_completion_cap():
    from biflok import llm

    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["max_tokens"])
        return completion("{}")

    async def scenario():
        backend = Backend(url="http://model.test/v1", model="fixture", disable_thinking=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     base_url="http://fixture.test") as client:
            await llm.complete_tool(client, backend, [{"role": "user", "content": "hi"}], [], 5)
            with llm.tool_call_tokens(runner.RAW_TEXT_TOKENS):
                await llm.complete_tool(client, backend, [{"role": "user", "content": "hi"}], [], 5)
            await llm.complete_tool(client, backend, [{"role": "user", "content": "hi"}], [], 5)

    run(scenario())
    assert seen == [384, runner.RAW_TEXT_TOKENS, 384]


def test_member_out_of_tool_budget_is_asked_once_to_answer(team_db):
    run(_member_exhausted_scenario(team_db))


async def _member_exhausted_scenario(engine):
    # Live W2-92: members spent their tool budget on lookups and the pipeline returned its
    # canned "couldn't finish" line, which was posted as their contribution.
    from biflok import pipeline

    person = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(engine, person, "review_board", rounds=2)
    created = await start_run(engine, team_id, person, "Approve the new routine?")
    model = model_for({
        "MARKER-ALPHA": [watch("proposal"), final("revised proposal")],
        "MARKER-BETA": [watch("Verdict: approve\nchecklist b")],
        "MARKER-GAMMA": [watch("Verdict: concerns\nchecklist c")],
    })
    original = runner.run_instruction
    seen: list[tuple[str, str]] = []

    async def exhausted_once(state, person_key, instruction, *args, **kwargs):
        bee_id = str((kwargs.get("bee") or {}).get("id") or "")
        seen.append((bee_id, instruction))
        if bee_id == "team-bee-b" and sum(1 for ref, _ in seen if ref == bee_id) == 1:
            return {
                "summary": pipeline.EXHAUSTED, "status": pipeline.EXHAUSTED, "facts": {},
                "changed": False, "notify": False, "message": pipeline.EXHAUSTED,
                "structured": False, "outcome": "budget_exceeded", "trace_id": None,
            }
        return await original(state, person_key, instruction, *args, **kwargs)

    with patch.object(team_runner.runner, "run_instruction", exhausted_once):
        row, _events = await run_with_model(engine, created["id"], model)
    assert row["status"] == "done"
    posts = await fetch_posts(engine, row["thread_id"])
    assert [post["body"] for post in posts] == [
        "proposal", "Verdict: approve\nchecklist b",
        "Verdict: concerns\nchecklist c", "revised proposal",
    ]
    retries = [instruction for ref, instruction in seen if ref == "team-bee-b"]
    assert len(retries) == 2
    assert not retries[0].endswith(team_runner.ANSWER_NOW)
    assert retries[1].endswith(team_runner.ANSWER_NOW)


# ---------------------------------------------------------------------------
# Tool stripping, budget, dissent, Pause all, cancel.
# ---------------------------------------------------------------------------


def test_team_member_tools_strip_writes_in_real_requests(team_db):
    run(_write_tools_scenario(team_db))


async def _write_tools_scenario(engine):
    person = await make_person(engine)
    await make_bees(engine, grants={"a": ["hive.*", "board.*"], "b": ["hive.*"]})
    team_id = await make_team(engine, person, "debate", rounds=1)
    created = await start_run(engine, team_id, person, "Check tools.")
    model = model_for({
        "MARKER-ALPHA": [watch("alpha")],
        "MARKER-BETA": [watch("beta")],
        "MARKER-GAMMA": [final("done")],
    })
    row, _events = await run_with_model(engine, created["id"], model)
    assert row["status"] == "done"
    offered = set()
    for request in model.by_marker["MARKER-ALPHA"]:
        offered.update(tool["function"]["name"] for tool in request.get("tools", []))
    assert "board.read" in offered
    assert "research.get" in offered
    for write_tool in (
        "board.post", "board.reply", "hive.automation.create", "hive.automation.update",
        "hive.automation.delete", "hive.bee.create", "hive.bee.update", "hive.bee.delete",
        "research.start",
    ):
        assert write_tool not in offered
    write_states = {
        "board.post", "board.reply", "board.react", "board.hide",
        "hive.automation.create", "hive.automation.update", "hive.automation.delete",
        "hive.bee.create", "hive.bee.update", "hive.bee.delete", "research.start",
    }
    assert offered.isdisjoint(write_states)


def test_budget_stops_partial_with_answer(team_db):
    run(_budget_scenario(team_db))


async def _budget_scenario(engine):
    person = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(
        engine, person, "parallel_reconcile", rounds=2,
        budget={"model_calls": 1, "seconds": 600},
    )
    created = await start_run(engine, team_id, person, "Explain the tradeoff.")
    model = model_for({
        "MARKER-ALPHA": [watch("angle a")],
        "MARKER-BETA": [watch("angle b")],
        "MARKER-GAMMA": [final("should not run")],
    })
    row, _events = await run_with_model(engine, created["id"], model)
    assert row["status"] == "partial"
    assert row["answer"] == "angle a"
    assert row["finished_at"] is not None
    assert row["stats"]["stopped_reason"] == "budget"
    assert row["stats"]["model_calls"] == 1
    posts = await fetch_posts(engine, row["thread_id"])
    assert [post["body"] for post in posts] == ["angle a"]
    assert model.member_calls == 1
    runs = await fetch_runs(engine, row["id"])
    assert runs[0]["outcome"] == "budget_exceeded"
    jobs = await fetch_jobs(engine, person)
    assert len(jobs) == 1
    assert "angle a" in jobs[0]["message"]


def test_dissent_filled_when_judge_overrides(team_db):
    run(_dissent_scenario(team_db))


async def _dissent_scenario(engine):
    person = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(engine, person, "debate", rounds=1)
    created = await start_run(engine, team_id, person, "Is the cost acceptable?")
    model = model_for(
        {
            "MARKER-ALPHA": [watch("For: yes, it helps")],
            "MARKER-BETA": [watch("Against: no, cost too high")],
            "MARKER-GAMMA": [final("The judge chooses yes.", dissent="")],
        },
        verifier=lambda text: (
            "no" if "Against: no, cost too high" in text else "yes"
        ),
    )
    row, _events = await run_with_model(engine, created["id"], model)
    assert row["status"] == "done"
    assert row["answer"] == "The judge chooses yes."
    assert row["dissent"] is not None
    assert "Against: no, cost too high" in row["dissent"]
    assert "Beta" in row["dissent"] and "side_b" in row["dissent"]
    assert model.verifier_calls == 2
    assert all("Does the answer address" in request["messages"][-1]["content"]
               for request in model.requests if len(request["messages"]) == 1)
    jobs = await fetch_jobs(engine, person)
    assert len(jobs) == 1
    assert "Dissent:" in jobs[0]["message"]
    assert "Against: no, cost too high" in jobs[0]["message"]


def test_pause_all_stops_before_next_round(team_db):
    run(_pause_scenario(team_db))


async def _pause_scenario(engine):
    person = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(engine, person, "debate", rounds=2)
    created = await start_run(engine, team_id, person, "Pause test question.")

    async def hook(event):
        if event["kind"] == "member" and event["index"] == 2:
            await runner.save_hive_settings(
                engine, "team-test", runner.HiveSettings(paused=True),
            )

    model = model_for({
        "MARKER-ALPHA": [watch("alpha r1")],
        "MARKER-BETA": [watch("beta r1")],
        "MARKER-GAMMA": [final("should not run")],
    }, hook=hook)
    row, _events = await run_with_model(engine, created["id"], model)
    assert row["status"] == "partial"
    assert row["stats"]["stopped_reason"] == "paused"
    assert row["answer"] == "beta r1"
    posts = await fetch_posts(engine, row["thread_id"])
    assert [post["body"] for post in posts] == ["alpha r1", "beta r1"]
    assert model.member_calls == 2
    assert row["round"] == 1
    runs = await fetch_runs(engine, row["id"])
    assert runs[0]["outcome"] == "skipped"


def test_cancel_stops_and_keeps_cancelled(team_db):
    run(_cancel_scenario(team_db))


async def _cancel_scenario(engine):
    person = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(engine, person, "debate", rounds=2)
    created = await start_run(engine, team_id, person, "Cancel test question.")

    async def hook(event):
        if event["kind"] == "member" and event["index"] == 2:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    UPDATE team_runs SET status = 'cancelled' WHERE id = :id
                """), {"id": created["id"]})

    model = model_for({
        "MARKER-ALPHA": [watch("alpha r1")],
        "MARKER-BETA": [watch("beta r1")],
        "MARKER-GAMMA": [final("should not run")],
    }, hook=hook)
    row, _events = await run_with_model(engine, created["id"], model)
    assert row["status"] == "cancelled"
    assert row["finished_at"] is not None
    posts = await fetch_posts(engine, row["thread_id"])
    assert [post["body"] for post in posts] == ["alpha r1", "beta r1"]
    assert model.member_calls == 2
    runs = await fetch_runs(engine, row["id"])
    assert runs[0]["outcome"] == "cancelled"
    assert await fetch_jobs(engine, person) == []

    # Cancelled before the run starts is a no-op that stays cancelled.
    second = await start_run(engine, team_id, person, "Already cancelled.")
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE team_runs SET status = 'cancelled' WHERE id = :id
        """), {"id": second["id"]})
    model2 = model_for({})
    row2, _events2 = await run_with_model(engine, second["id"], model2)
    assert row2["status"] == "cancelled"
    assert row2["finished_at"] is not None
    assert model2.member_calls == 0
    assert row2["thread_id"] is None


def test_transcript_visibility_follows_starting_person(team_db):
    run(_visibility_scenario(team_db))


async def _visibility_scenario(engine):
    owner = await make_person(engine)
    other = await make_person(engine)
    await make_bees(engine)
    team_id = await make_team(engine, owner, "parallel_reconcile", rounds=1)
    created = await start_run(engine, team_id, owner, "Visible only to me?")
    model = model_for({
        "MARKER-ALPHA": [watch("angle a")],
        "MARKER-BETA": [watch("angle b")],
        "MARKER-GAMMA": [final("merged answer")],
    })
    row, _events = await run_with_model(engine, created["id"], model)
    thread = await fetch_thread(engine, row["thread_id"])
    assert thread["visibility"] == "person"
    assert thread["person_key"] == owner
    assert thread["created_by_kind"] == "team"

    owner_ctx = CallContext.for_person(owner, engine=engine)
    read = await actions.call("board.read", {"thread_id": row["thread_id"]}, owner_ctx)
    assert len(read["posts"]) == 3
    assert read["thread"]["visibility"] == "person"

    other_ctx = CallContext.for_person(other, engine=engine)
    with pytest.raises(actions.ActionError):
        await actions.call("board.read", {"thread_id": row["thread_id"]}, other_ctx)
    listed = await actions.call("board.list", {}, other_ctx)
    assert row["thread_id"] not in {item["id"] for item in listed["threads"]}

    admin_ctx = CallContext.for_person(other, is_admin=True, engine=engine)
    admin_read = await actions.call(
        "board.read", {"thread_id": row["thread_id"]}, admin_ctx,
    )
    assert len(admin_read["posts"]) == 3
