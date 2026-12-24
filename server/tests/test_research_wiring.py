"""W2-33 Researcher wiring: report intent, routing, chat tool, Matrix and evals.

All models and Matrix HTTP are httpx MockTransport scripts; database tests run on the
disposable PostgreSQL server offered by ``tools/fresh_install_db.py``. No live Home
Assistant, Matrix, notification, GitHub, registry, web, search or model call is made.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from biflok import conversation, matrix_bot, matrix_research, notify, pipeline
from biflok.api import create_app
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn, TurnTrace
from biflok.identity import Principal
from biflok.research import engine as research_engine
from biflok.research import intent as research_intent
from biflok.research import worker as research_worker
from biflok.routing.catalog import Catalog, RoutingConfig
from biflok.routing.engine import Router, RoutingInput
from biflok.settings_store import SecretBox
from biflok.tools.hive import hive_tools
from biflok.tools.policy import Approvals

from test_hive_guardrails import database, requires_database, run  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
RESEARCH_CASES = json.loads((ROOT / "eval" / "research_cases.json").read_text())
POSITIVE = [case for case in RESEARCH_CASES if case["expected"]["report"]]
NEGATIVE = [case for case in RESEARCH_CASES if not case["expected"]["report"]]


@pytest.fixture
def wiring_db(database):
    async def clean():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner LIKE 'rw-%'"))
            await connection.execute(text(
                "DELETE FROM research_reports WHERE person_key LIKE 'rw-%'"
            ))
            await connection.execute(text("DELETE FROM turns WHERE messages::jsonb "
                                          "#>> '{context,principal,person_key}' LIKE 'rw-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'rw-%'"))

    run(clean())
    yield database
    run(clean())


# ---------------------------------------------------------------------------
# Intent and eval corpus.
# ---------------------------------------------------------------------------


def test_research_cases_cover_da_en_depths_and_negatives():
    languages = {case["language"] for case in RESEARCH_CASES}
    assert languages == {"en", "da"}
    for language in languages:
        depths = {
            case["expected"]["depth"] for case in POSITIVE if case["language"] == language
        }
        assert depths == {"quick", "normal", "deep"}, language
    for case in NEGATIVE:
        assert set(case["expected"]) == {"report"}, case["id"]
        assert case["expected"]["report"] is False


def test_intent_matches_positive_cases_and_excludes_negatives():
    for case in RESEARCH_CASES:
        utterance, expected = case["utterance"], case["expected"]
        assert research_intent.is_report_request(utterance) is expected["report"], case["id"]
        if expected["report"]:
            assert research_intent.report_depth(utterance) == expected["depth"], case["id"]
            assert expected["expert"] == "research"
            assert expected["tool"] == "research.start"
        else:
            assert not research_intent.asks_for_report(utterance), case["id"]


def test_asks_for_report_excludes_report_back_and_matches_reports():
    assert not research_intent.asks_for_report("Research the model card and report back.")
    assert research_intent.is_report_request("Research the model card and report back.")
    for text in (
        "Do a deep dive into heat pumps",
        "Do deep research on heat pumps",
        "Write a report about heat pumps",
        "Make a report on heat pumps",
        "Lav en rapport om varmepumper",
        "Skriv en rapport om varmepumper",
        "Undersøg grundigt om varmepumper",
        "Find out properly about heat pumps",
    ):
        assert research_intent.asks_for_report(text), text
    for text in ("What's the weather?", "Search my mail", "Hvordan bliver vejret i morgen?"):
        assert not research_intent.asks_for_report(text), text


def test_depth_precedence_is_quick_then_deep_then_normal():
    assert research_intent.report_depth("quick deep research") == "quick"
    assert research_intent.report_depth("hurtigt research om varmepumper") == "quick"
    assert research_intent.report_depth("do a deep dive") == "deep"
    assert research_intent.report_depth("undersøg grundigt") == "deep"
    assert research_intent.report_depth("lav en rapport") == "deep"
    assert research_intent.report_depth("research heat pumps") == "normal"


# ---------------------------------------------------------------------------
# Routing catalog.
# ---------------------------------------------------------------------------


class RoutingTests:
    pass


def test_saved_routing_config_still_loads_with_extended_research_words():
    baseline = Catalog()
    config = baseline.config.model_copy(deep=True)
    catalog = baseline.with_config(RoutingConfig.model_validate(config.model_dump()))
    hits = Router(catalog).keyword_hits("Do a deep dive into heat pumps")
    assert "research" in hits


def test_router_routes_report_wording_to_research_expert_and_capability():
    async def scenario():
        router = Router(Catalog())
        for case in POSITIVE:
            result = await router.route(RoutingInput(text=case["utterance"]))
            assert result.lane != "silent", case["id"]
            assert result.expert == "research", case["id"]
            assert "research" in result.capabilities, case["id"]
        for case in NEGATIVE:
            result = await router.route(RoutingInput(text=case["utterance"]))
            assert "research" not in (result.capabilities or ()), case["id"]

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Chat tools and guidance.
# ---------------------------------------------------------------------------


def chat_tool_state():
    return SimpleNamespace(
        settings=Settings(
            api_key="fixture",
            primary=Backend(url="http://model.test/v1", model="fixture"),
            tools_enabled=True, tool_selection="keywords",
        ),
        db=None, bridge=BridgeCache(), client=None, router=Router(Catalog()),
        configured_tools=[], approvals=Approvals(b"fixture"), secret_box=None,
    )


def chat_turn(text: str, person: str = "alice") -> Turn:
    turn = Turn(text=text, assistant_id="biflok")
    turn._principal = Principal(person, "verified", "console_user", (), "adult")
    return turn


def test_matching_tools_picks_research_start_only_for_report_wording():
    state = SimpleNamespace(db=None, configured_tools=[], runner_dispatcher=None,
                            client=None, settings=None)
    tools = hive_tools(state, chat_turn("hello"), owner="alice", channel="chat")
    for case in POSITIVE:
        ids = {tool.id for tool in pipeline.matching_tools(tools, case["utterance"])}
        assert "research.start" in ids, case["id"]
    for case in NEGATIVE:
        ids = {tool.id for tool in pipeline.matching_tools(tools, case["utterance"])}
        assert "research.start" not in ids, case["id"]


def test_runtime_for_and_tools_for_turn_offer_research_start_and_guidance():
    state = chat_tool_state()
    state.settings = state.settings.model_copy(update={"web_search_url": None})
    positive = "Lav en rapport om varmepumper"
    turn = chat_turn(positive)
    runtime = pipeline.runtime_for(state, turn, request_text=positive, trace=TurnTrace(),
                                   selection_text=positive)
    assert "research.start" in runtime.registry.tools
    assert {"research.start", "research.status", "research.get"} <= set(runtime.registry.tools)
    negative = chat_turn("What's the weather?")
    other = pipeline.runtime_for(state, negative, request_text=negative.text,
                                 trace=TurnTrace(), selection_text=negative.text)
    assert "research.start" not in other.registry.tools

    messages = [{"role": "system", "content": "Fixture."},
                {"role": "user", "content": positive}]
    trace = TurnTrace()
    offered = conversation.tools_for_turn(
        state, turn, turn, trace, None, messages, 30, None,
    )
    assert "research.start" in offered.registry.tools
    joined = "\n".join(str(message.get("content") or "") for message in messages)
    assert "Researcher report: call research.start" in joined
    assert "depth 'deep'" in joined
    assert joined.count(conversation.RESEARCH_REPORT_MARKER) == 1

    conversation.add_research_report_guidance(messages, positive)
    assert "\n".join(str(message.get("content") or "") for message in messages) \
        .count(conversation.RESEARCH_REPORT_MARKER) == 1


def test_search_first_is_disabled_for_report_requests_only():
    route = SimpleNamespace(route=SimpleNamespace(
        expert="research", capabilities=["research"], reason="keyword",
    ))
    assert not conversation.search_first(route, "Do a deep dive into heat pumps")
    assert not conversation.search_first(route, "Lav en rapport om varmepumper")
    assert conversation.search_first(route, "What's a knockbox?")


# ---------------------------------------------------------------------------
# Scripted chat turn.
# ---------------------------------------------------------------------------


def tool_call(name: str, arguments: dict, number: int = 1) -> dict:
    return {"choices": [{"message": {"content": None, "tool_calls": [{
        "id": f"call-{number}", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}, "finish_reason": "tool_calls"}]}


def text_reply(text: str) -> dict:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class ResearchModel:
    def __init__(self, question: str, depth: str) -> None:
        self.question = question
        self.depth = depth
        self.requests: list[dict] = []
        self.results: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        tool_messages = [message for message in body["messages"]
                         if message.get("role") == "tool"]
        if not tool_messages:
            return httpx.Response(200, json=tool_call("research.start", {
                "question": self.question, "depth": self.depth,
                "reason": "The person asked for a report",
            }, 1))
        self.results.append(json.loads(tool_messages[-1]["content"]))
        return httpx.Response(200, json=text_reply("I started the research report."))


class PlainModel:
    def __init__(self) -> None:
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        return httpx.Response(200, json=text_reply("It looks mild today."))


def make_chat_app(engine, model):
    app = create_app()
    client = httpx.AsyncClient(transport=httpx.MockTransport(model), base_url="http://model.test/v1")
    app.state.db = engine
    app.state.client = client
    app.state.settings = Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        tools_enabled=True,
        tool_selection="keywords",
        tool_rounds=6,
    )
    app.state.bridge = BridgeCache()
    app.state.approvals = Approvals(b"fixture-key")
    app.state.secret_box = SecretBox(None)
    app.state.configured_tools = []
    app.state.tool_confirmations = {}
    return app, client


async def make_person(engine) -> str:
    key = f"rw-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone)
            VALUES (:key, 'Research wiring fixture', 'adult', 'UTC')
        """), {"key": key})
    return key


@requires_database
def test_chat_report_request_calls_research_start_with_depth(wiring_db):
    async def scenario():
        engine = wiring_db
        owner = await make_person(engine)
        model = ResearchModel("Write a quick research report on heat pumps", "quick")
        app, client = make_chat_app(engine, model)
        try:
            with patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)):
                reply, trace_id = await conversation.run_turn(
                    chat_turn("Write a quick research report on heat pumps", owner),
                    SimpleNamespace(app=app), "console",
                )
        finally:
            await client.aclose()
        assert trace_id
        assert reply.text == "I started the research report."
        first = model.requests[0]
        offered = {tool["function"]["name"] for tool in first.get("tools", [])}
        assert "research.start" in offered
        joined = "\n".join(str(message.get("content") or "") for message in first["messages"])
        assert "Researcher report: call research.start" in joined
        assert "depth 'quick'" in joined
        assert model.results and model.results[0]["data"]["status"] == "queued"
        async with engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT id, question, depth, status, stats FROM research_reports
                WHERE person_key = :owner
            """), {"owner": owner})).mappings().one()
        stats = row["stats"]
        stats = json.loads(stats) if isinstance(stats, str) else stats
        assert row["id"] == model.results[0]["data"]["report_id"]
        assert row["question"] == "Write a quick research report on heat pumps"
        assert row["depth"] == "quick"
        assert row["status"] == "queued"
        assert stats["origin"] == "chat"

    asyncio.run(scenario())


@requires_database
def test_chat_plain_question_never_starts_a_report(wiring_db):
    async def scenario():
        engine = wiring_db
        owner = await make_person(engine)
        for utterance in ("What's the weather?", "Search my mail"):
            model = PlainModel()
            app, client = make_chat_app(engine, model)
            try:
                with patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)):
                    reply, trace_id = await conversation.run_turn(
                        chat_turn(utterance, owner), SimpleNamespace(app=app), "console",
                    )
            finally:
                await client.aclose()
            assert trace_id and reply.text == "It looks mild today."
            first = model.requests[0]
            offered = {tool["function"]["name"] for tool in first.get("tools", [])}
            assert "research.start" not in offered, utterance
            joined = "\n".join(str(message.get("content") or "") for message in first["messages"])
            assert conversation.RESEARCH_REPORT_MARKER not in joined, utterance
        async with engine.connect() as connection:
            count = await connection.scalar(text(
                "SELECT count(*) FROM research_reports WHERE person_key = :owner"
            ), {"owner": owner})
        assert count == 0

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Matrix research and worker delivery.
# ---------------------------------------------------------------------------


@requires_database
def test_matrix_report_request_creates_report_and_skips_collect(wiring_db, monkeypatch):
    async def scenario():
        engine = wiring_db
        person = await make_person(engine)
        sender = f"@{person}:matrix.test"
        event_id = "$rw-report-" + uuid4().hex[:8]
        homeserver = "https://matrix.test"
        bot = "@biflok:matrix.test"
        room = "!private:matrix.test"
        instruction = "Lav en rapport om varmepumper"
        async with engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:person, 'matrix', :sender, 'verified')
            """), {"person": person, "sender": sender})
        collect = AsyncMock(side_effect=AssertionError("collect must not run for a report"))
        monkeypatch.setattr(matrix_research, "collect", collect)
        args = dict(event_id=event_id, person_key=person, homeserver=homeserver,
                    bot_user=bot, room_id=room, sender=sender, instruction=instruction)
        assert await matrix_research.enqueue(engine, **args)
        async with engine.begin() as connection:
            await connection.execute(text("""
                UPDATE matrix_research SET next_attempt = now() WHERE event_id = :event_id
            """), {"event_id": event_id})
        job = await matrix_research.claim(engine)
        assert job["event_id"] == event_id
        await matrix_research.process(SimpleNamespace(db=engine), job)
        collect.assert_not_awaited()
        async with engine.connect() as connection:
            report = (await connection.execute(text("""
                SELECT id, question, depth, status, stats FROM research_reports
                WHERE person_key = :person
            """), {"person": person})).mappings().one()
            row = (await connection.execute(text("""
                SELECT finished_at, lease_token, outcome, reply, delivery
                FROM matrix_research WHERE event_id = :event_id
            """), {"event_id": event_id})).mappings().one()
            jobs = await connection.scalar(text(
                "SELECT count(*) FROM jobs WHERE owner = :person"
            ), {"person": person})
        stats = report["stats"]
        stats = json.loads(stats) if isinstance(stats, str) else stats
        assert report["question"] == instruction
        assert report["depth"] == "deep"
        assert report["status"] == "queued"
        assert stats["origin"] == "matrix"
        assert stats["matrix"] == {
            "event_id": event_id, "homeserver": homeserver, "bot_user": bot,
            "room_id": room, "sender": sender,
        }
        assert row["finished_at"] is not None and row["lease_token"] is None
        assert row["outcome"] == "report_started"
        assert row["reply"] is None and row["delivery"] == "inbox"
        assert jobs == 0

    asyncio.run(scenario())


async def mark_report_done(engine, report_id: int, summary: str) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE research_reports
            SET status = 'done', summary = :summary, body = 'Body [1].', finished_at = now()
            WHERE id = :id
        """), {"id": report_id, "summary": summary})


@requires_database
def test_worker_delivers_matrix_report_inbox_and_matrix_once(wiring_db, monkeypatch):
    async def scenario():
        engine = wiring_db
        person = await make_person(engine)
        homeserver = "https://matrix.test"
        bot = "@biflok:matrix.test"
        room = "!private:matrix.test"
        sender = f"@{person}:matrix.test"
        event_id = "$rw-event-" + uuid4().hex[:8]
        metadata = {
            "event_id": event_id, "homeserver": homeserver, "bot_user": bot,
            "room_id": room, "sender": sender,
        }
        report_id = await research_engine.create_report(
            engine, person, "Lav en rapport om varmepumper", "deep",
            origin="matrix", metadata={"matrix": metadata},
        )
        await mark_report_done(engine, report_id, "Matrix summary.")

        expected = (
            f"Matrix summary.\n\nFull report: https://console.test/#/hive/research/{report_id}"
        )
        sent: list[httpx.Request] = []

        async def settings(self):
            return matrix_bot.MatrixBotSettings(url=homeserver, token="fixture", enabled=True)

        def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/whoami"):
                return httpx.Response(200, json={"user_id": bot})
            if request.url.path.endswith("/joined_members"):
                return httpx.Response(200, json={"joined": {sender: {}, bot: {}}})
            if request.url.path.endswith("/state/m.room.encryption"):
                return httpx.Response(404, json={"errcode": "M_NOT_FOUND"})
            sent.append(request)
            return httpx.Response(200, json={"event_id": "$sent"})

        async def client(self, settings):
            self._client = httpx.AsyncClient(
                base_url=homeserver, transport=httpx.MockTransport(respond),
            )
            return self._client

        outbound: list[dict] = []

        async def remember(engine_arg, **kwargs):
            assert engine_arg is engine
            outbound.append(kwargs)

        monkeypatch.setattr(matrix_bot.MatrixLoop, "settings", settings)
        monkeypatch.setattr(matrix_bot.MatrixLoop, "client", client)
        monkeypatch.setattr(notify, "remember_outbound", remember)
        state = SimpleNamespace(
            db=engine, settings=SimpleNamespace(console_url="https://console.test"),
        )
        assert await research_worker.deliver_report(state, report_id) is True
        assert await research_worker.deliver_report(state, report_id) is True
        assert len(sent) == 1
        request = sent[0]
        payload = json.loads(request.content)
        assert request.method == "PUT" and "m.room.message" in request.url.path
        assert payload["body"] == expected
        assert payload["m.relates_to"]["m.in_reply_to"]["event_id"] == event_id
        assert len(outbound) == 1
        assert outbound[0] == {
            "person_key": person, "channel": "matrix", "text": expected,
            "room_id": room, "outbound_kind": "background",
        }
        report = await research_engine.get_report(engine, report_id)
        assert report["stats"]["matrix_delivered"] is True
        async with engine.connect() as connection:
            jobs = (await connection.execute(text("""
                SELECT kind, message, status, notify_status FROM jobs
                WHERE owner = :owner ORDER BY id
            """), {"owner": person})).mappings().all()
        assert len(jobs) == 1
        assert jobs[0]["kind"] == "intention"
        assert jobs[0]["message"] == expected
        assert (jobs[0]["status"], jobs[0]["notify_status"]) == ("delivered", "skipped")

    asyncio.run(scenario())


@requires_database
def test_worker_matrix_failure_leaves_the_inbox_job_as_fallback(wiring_db, monkeypatch):
    async def scenario():
        engine = wiring_db
        person = await make_person(engine)
        homeserver = "https://matrix.test"
        bot = "@biflok:matrix.test"
        room = "!private:matrix.test"
        sender = f"@{person}:matrix.test"
        event_id = "$rw-fail-" + uuid4().hex[:8]
        report_id = await research_engine.create_report(
            engine, person, "Lav en rapport om varmepumper", "deep", origin="matrix",
            metadata={"matrix": {
                "event_id": event_id, "homeserver": homeserver, "bot_user": bot,
                "room_id": room, "sender": sender,
            }},
        )
        await mark_report_done(engine, report_id, "Fallback summary.")
        requests: list[httpx.Request] = []

        async def settings(self):
            return matrix_bot.MatrixBotSettings(url=homeserver, token="fixture", enabled=True)

        def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/whoami"):
                return httpx.Response(200, json={"user_id": bot})
            if request.url.path.endswith("/joined_members"):
                return httpx.Response(200, json={"joined": {sender: {}, bot: {}}})
            if request.url.path.endswith("/state/m.room.encryption"):
                return httpx.Response(404, json={"errcode": "M_NOT_FOUND"})
            requests.append(request)
            return httpx.Response(500, json={"errcode": "M_UNKNOWN"})

        async def client(self, settings):
            self._client = httpx.AsyncClient(
                base_url=homeserver, transport=httpx.MockTransport(respond),
            )
            return self._client

        monkeypatch.setattr(matrix_bot.MatrixLoop, "settings", settings)
        monkeypatch.setattr(matrix_bot.MatrixLoop, "client", client)
        state = SimpleNamespace(
            db=engine, settings=SimpleNamespace(console_url="https://console.test"),
        )
        assert await research_worker.deliver_report(state, report_id) is True
        assert len(requests) == 1
        report = await research_engine.get_report(engine, report_id)
        assert not report["stats"].get("matrix_delivered")
        async with engine.connect() as connection:
            job = (await connection.execute(text("""
                SELECT message, status FROM jobs WHERE owner = :owner
            """), {"owner": person})).mappings().one()
        assert "Fallback summary." in job["message"]
        assert job["status"] == "delivered"

    asyncio.run(scenario())
