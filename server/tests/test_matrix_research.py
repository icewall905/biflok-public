import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import conversation_settings, matrix_bot, matrix_research, pipeline
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.identity import Principal
from biflok.tools.execution import Budget
from biflok.tools.policy import Approvals
from biflok.tools.web_search import result


def test_research_budget_is_separate_from_other_tools():
    budget = Budget(2, research_remaining=pipeline.RESEARCH_CALLS)
    assert all(budget.consume("web_search") for _ in range(64))
    assert not budget.consume("web.fetch")
    assert budget.consume("ha.state")
    assert budget.remaining == 1
    assert pipeline.RESEARCH_ROUNDS == 32


def test_request_and_source_filters():
    assert matrix_research.requested("Research the model for GM duties and get back to me")
    assert matrix_research.requested("Look into its model card and let me know what you find")
    assert not matrix_research.requested("Research the model for GM duties")
    assert not matrix_research.requested("Switch off the light and get back to me")
    assert result({"url": "http:///go/v1/broken", "title": "Bad redirect"}) is None


def test_worker_collects_public_evidence_with_a_real_deadline(monkeypatch):
    async def scenario():
        async def preferences(engine):
            return conversation_settings.ConversationSettings(), 0

        def respond(request):
            if request.url.path == "/search":
                return httpx.Response(200, json={"results": [
                    {"url": "https://example.test/card", "title": "Model card"},
                ]})
            import json
            body = json.loads(request.content)
            assert {tool["function"]["name"] for tool in body["tools"]} == {
                "web_search", "web.fetch", "hf.search_models",
            }
            if any(message["role"] == "tool" for message in body["messages"]):
                message = {"role": "assistant", "content": "Source: https://example.test/card"}
            else:
                message = {"role": "assistant", "tool_calls": [
                    {"id": "search", "type": "function",
                     "function": {"name": "web_search", "arguments": '{"query":"model card"}'}},
                ]}
            return httpx.Response(200, json={"choices": [{"message": message}]})

        monkeypatch.setattr(conversation_settings, "get", preferences)
        settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                            web_search_url="http://search.test")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            answer, outcome, evidence = await matrix_research.collect(
                SimpleNamespace(db=None, client=client, settings=settings, approvals=Approvals(b"fixture")),
                {"event_id": "$collect", "instruction": "Research the model card and report back."},
                Principal("fixture", "verified", "matrix", kind="adult"),
            )
        assert outcome == "ok"
        assert "https://example.test/card" in answer and "https://example.test/card" in evidence

    asyncio.run(scenario())


@pytest.mark.skipif(os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires disposable PostgreSQL")
def test_recovered_lease_and_matrix_retry_use_the_saved_reply(monkeypatch):
    async def scenario():
        engine = create_async_engine(database_url())
        person = f"research-{uuid4().hex[:12]}"
        sender = f"@{person}:matrix.test"
        event_id, room, bot = "$" + person, "!private:matrix.test", "@biflok:matrix.test"
        homeserver = "https://matrix.test"
        sent = []
        reply = "A sourced research result " + "with details " * 200 + "and a source link."

        async def collect(state, job, principal):
            assert principal.person_key == person
            assert not sent
            return reply, "ok", "[]"

        async def settings(self):
            return matrix_bot.MatrixBotSettings(url=homeserver, token="fixture", enabled=True)

        def respond(request):
            if request.url.path.endswith("/whoami"):
                return httpx.Response(200, json={"user_id": bot})
            if request.url.path.endswith("/joined_members"):
                return httpx.Response(200, json={"joined": {sender: {}, bot: {}}})
            if request.url.path.endswith("/state/m.room.encryption"):
                return httpx.Response(404, json={"errcode": "M_NOT_FOUND"})
            sent.append(request)
            return httpx.Response(503 if len(sent) == 1 else 200, json={})

        async def client(self, settings):
            self._client = httpx.AsyncClient(base_url=homeserver, transport=httpx.MockTransport(respond))
            return self._client

        async def make_due():
            async with engine.begin() as connection:
                await connection.execute(text("UPDATE matrix_research SET next_attempt = now() "
                                              "WHERE event_id = :event_id"), {"event_id": event_id})

        monkeypatch.setattr(matrix_research, "collect", collect)
        monkeypatch.setattr(matrix_bot.MatrixLoop, "settings", settings)
        monkeypatch.setattr(matrix_bot.MatrixLoop, "client", client)
        try:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:person, 'Research tester', 'adult', 'UTC')
                """), {"person": person})
                await connection.execute(text("""
                    INSERT INTO person_identities (person_key, kind, value, trust)
                    VALUES (:person, 'matrix', :sender, 'verified')
                """), {"person": person, "sender": sender})
            args = dict(event_id=event_id, person_key=person, homeserver=homeserver, bot_user=bot,
                        room_id=room, sender=sender, instruction="Research this and report back.")
            assert await matrix_research.enqueue(engine, **args)
            assert await matrix_research.enqueue(engine, **args)
            await make_due()
            abandoned = await matrix_research.claim(engine)
            assert abandoned["event_id"] == event_id
            assert await matrix_research.claim(engine) is None
            await make_due()
            recovered = await matrix_research.claim(engine)
            assert recovered["lease_token"] != abandoned["lease_token"]
            await matrix_research.finish(engine, abandoned)
            await matrix_research.process(SimpleNamespace(db=engine), recovered)
            assert len(sent) == 1

            await make_due()
            delivery = await matrix_research.claim(engine)
            assert delivery["reply"] == reply
            await matrix_research.process(SimpleNamespace(db=engine), delivery)
            assert await matrix_research.claim(engine) is None
            assert len(sent) == 2 and sent[0].url == sent[1].url
            assert sent[0].content == sent[1].content
            assert event_id.encode() in sent[1].content
            assert reply.encode() in sent[1].content

            # If the room is unavailable, the same saved result becomes a private inbox entry.
            args["event_id"] += "-inbox"
            assert await matrix_research.enqueue(engine, **args)
            event_id = args["event_id"]
            await make_due()
            fallback = dict(await matrix_research.claim(engine), reply=reply, outcome="partial")
            await matrix_research.finish(engine, fallback, inbox=True)
            async with engine.connect() as connection:
                inbox = (await connection.execute(text("""
                    SELECT status, message, notify_status FROM jobs WHERE owner = :person
                """), {"person": person})).one()
            assert tuple(inbox) == ("delivered", reply, "skipped")
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM jobs WHERE owner = :person"), {"person": person})
                await connection.execute(text("DELETE FROM people WHERE key = :person"), {"person": person})
            await engine.dispose()

    asyncio.run(scenario())


def test_saved_voice_research_goes_only_to_the_owners_inbox(monkeypatch):
    from unittest.mock import AsyncMock

    principal = SimpleNamespace(kind="adult", person_key="adult-owner")
    resolve = AsyncMock(return_value=principal)
    send_to_matrix = AsyncMock(side_effect=AssertionError("voice research is private inbox delivery"))
    finish = AsyncMock()
    monkeypatch.setattr(matrix_research.identity, "console_principal", resolve)
    monkeypatch.setattr(matrix_research.identity, "matrix_principal", send_to_matrix)
    monkeypatch.setattr(matrix_research, "finish", finish)
    state = SimpleNamespace(db=object())
    job = {
        "event_id": "voice:fixture",
        "person_key": principal.person_key,
        "homeserver": "",
        "reply": "A sourced result.",
    }

    asyncio.run(matrix_research.process(state, job))

    resolve.assert_awaited_once_with(state, principal.person_key, "verified")
    send_to_matrix.assert_not_awaited()
    finish.assert_awaited_once_with(state.db, job, inbox=True)


def test_voice_research_status_requires_a_standalone_question():
    assert matrix_research.asks_status("What’s the status of my research?")
    assert matrix_research.asks_status("Is my research ready?")
    assert not matrix_research.asks_status("Is my research ready, and can you read it out?")


def test_voice_research_status_reads_only_the_owners_voice_jobs():
    from unittest.mock import AsyncMock, MagicMock

    connection = AsyncMock()
    connection.execute.return_value = MagicMock()
    result = connection.execute.return_value.mappings.return_value
    engine = MagicMock()
    engine.connect.return_value.__aenter__.return_value = connection

    for job, spoken in [
        (None, "couldn't find"),
        (dict(finished_at=None, attempts=0), "is queued"),
        (dict(finished_at=None, attempts=1), "still in progress"),
        (dict(finished_at=True, delivery="inbox", outcome="ok"), "ready in your Biflok inbox"),
    ]:
        result.first.return_value = job
        assert spoken in asyncio.run(matrix_research.voice_status(engine, "owner"))
        statement, parameters = connection.execute.await_args.args
        assert "person_key = :person_key" in str(statement)
        assert "event_id LIKE 'voice:%'" in str(statement)
        assert parameters == {"person_key": "owner"}


def test_voice_research_cancellation_is_owner_scoped_and_revokes_worker_lease():
    from unittest.mock import AsyncMock, MagicMock

    assert matrix_research.asks_cancel("Cancel my voice research request.")
    assert not matrix_research.asks_cancel("Cancel my research and turn off the lights")

    connection = AsyncMock()
    connection.scalar.side_effect = [True, None]
    engine = MagicMock()
    engine.begin.return_value.__aenter__.return_value = connection

    assert "cancelled" in asyncio.run(matrix_research.cancel_voice_research(engine, "owner"))
    assert "isn't running" in asyncio.run(matrix_research.cancel_voice_research(engine, "owner"))
    command, parameters = connection.scalar.await_args.args
    statement = str(command)
    assert "lease_token = NULL" in statement
    assert "AND finished_at IS NULL" in statement
    assert "person_key = :person_key" in statement and "event_id LIKE 'voice:%'" in statement
    assert parameters == {"person_key": "owner"}


@pytest.mark.skipif(os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires disposable PostgreSQL")
def test_voice_cancel_prevents_delivery_from_an_already_leased_worker():
    async def scenario():
        engine = create_async_engine(database_url())
        person = f"voice-research-{uuid4().hex[:12]}"
        event_id = f"voice:{uuid4()}"
        try:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:person, 'Research tester', 'adult', 'UTC')
                """), {"person": person})
            assert await matrix_research.enqueue(
                engine, event_id=event_id, person_key=person, homeserver="", bot_user="",
                room_id="", sender="", instruction="Research this and report back.",
            )
            assert "queued" in await matrix_research.voice_status(engine, person)
            async with engine.begin() as connection:
                await connection.execute(text("""
                    UPDATE matrix_research SET next_attempt = now() WHERE event_id = :event_id
                """), {"event_id": event_id})
            claimed = await matrix_research.claim(engine)
            assert claimed["event_id"] == event_id
            assert "in progress" in await matrix_research.voice_status(engine, person)
            assert "cancelled" in await matrix_research.cancel_voice_research(engine, person)
            await matrix_research.finish(
                engine, dict(claimed, reply="A result that arrived after cancellation."), inbox=True,
            )
            assert "cancelled" in await matrix_research.voice_status(engine, person)
            assert await matrix_research.claim(engine) is None
            async with engine.connect() as connection:
                assert not await connection.scalar(text("""
                    SELECT EXISTS (SELECT 1 FROM jobs WHERE owner = :person)
                """), {"person": person})
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM people WHERE key = :person"), {"person": person})
            await engine.dispose()

    asyncio.run(scenario())


def test_saved_web_research_rechecks_the_console_identity_and_stays_private(monkeypatch):
    from unittest.mock import AsyncMock

    principal = SimpleNamespace(kind="adult", person_key="adult-owner")
    resolve = AsyncMock(return_value=principal)
    send_to_matrix = AsyncMock(side_effect=AssertionError("web research goes to the private inbox"))
    finish = AsyncMock()
    monkeypatch.setattr(matrix_research.identity, "console_account", resolve)
    monkeypatch.setattr(matrix_research.identity, "matrix_principal", send_to_matrix)
    monkeypatch.setattr(matrix_research, "finish", finish)
    state = SimpleNamespace(db=object())
    job = {
        "event_id": "web:fixture", "person_key": principal.person_key,
        "sender": "owner-account", "homeserver": "", "reply": "A sourced result.",
    }

    asyncio.run(matrix_research.process(state, job))

    resolve.assert_awaited_once_with(state, "owner-account")
    send_to_matrix.assert_not_awaited()
    finish.assert_awaited_once_with(state.db, job, inbox=True)
    finish.reset_mock()
    resolve.return_value = SimpleNamespace(kind="adult", person_key="someone-else")
    asyncio.run(matrix_research.process(state, job))
    finish.assert_awaited_once_with(state.db, job, outcome="identity_revoked")


def test_saved_research_sources_link_to_opened_pages_first_and_discard_invalid_links():
    from biflok.me_api import research_sources

    results = research_sources([
        {"tool": "web_search", "data": {"results": [
            {"url": "https://example.test/one", "title": "Search title"},
            {"url": "https://example.test/two", "title": "Second result"},
            {"url": "javascript:alert(1)", "title": "Unsafe"},
            {"url": "https://user:password@example.test/", "title": "Private"},
        ]}},
        {"tool": "web.fetch", "data": {
            "url": "https://example.test/original", "final_url": "https://example.test/one", "title": "Opened title",
        }},
    ])
    assert results == [
        {"url": "https://example.test/one", "title": "Opened title", "opened": True},
        {"url": "https://example.test/two", "title": "Second result", "opened": False},
    ]
