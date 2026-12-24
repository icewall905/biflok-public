"""A turn the gate keeps quiet writes nothing and costs nothing."""

from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import patch

import httpx

from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.conversation import MemoryStore, Turn, TurnTrace, person_context
from biflok.conversation_settings import ConversationSettings
from biflok.identity import Principal
from biflok.routing.catalog import Catalog
from biflok.routing.engine import ModelRoute, Router
from biflok.routing.live import StaticRouting


def silent_turn() -> Turn:
    turn = Turn(text="Under or they're gonna get healed?", satellite_id="assist_satellite.living_room")
    turn._principal = Principal("hugo", "recognized", "speaker_id", shared=True)
    return turn


class SilentTurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_silent_turn_queues_no_memory_and_keeps_no_transcript(self):
        turn = silent_turn()
        saved = {}

        async def store(engine, payload, spans):
            saved.update(payload)
            return 1

        async def transcript(*args, **kwargs):
            self.fail("a silent turn is not added to the transcript")

        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=None)))
        with (
            patch("biflok.conversation.db.save_trace", store),
            patch.object(TurnTrace, "keep_transcript", transcript),
        ):
            await TurnTrace().save(request, turn, "stream", 1, "ok", learn=True, silent=True)
        self.assertIsNone(saved["learning"])

    async def test_an_answered_turn_still_keeps_both(self):
        turn = silent_turn()
        kept = []

        async def store(engine, payload, spans):
            return 1

        async def transcript(self, request, turn, source, outcome, reply_text):
            kept.append(turn.text)

        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=None)))
        with (
            patch("biflok.conversation.db.save_trace", store),
            patch.object(TurnTrace, "keep_transcript", transcript),
        ):
            await TurnTrace().save(request, turn, "stream", 1, "ok", learn=True, reply_text="An answer.")
        self.assertEqual(kept, [turn.text])


class NoQueries:
    """A database that fails the test the moment a turn reads or writes it."""

    def __init__(self) -> None:
        self.queries = 0

    def __getattr__(self, name: str) -> Any:
        def used(*args, **kwargs):
            self.queries += 1
            raise AssertionError(f"a silent turn reached the database: {name}")
        return used


def events(response):
    return [(kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


class SilentTurnCostTests(unittest.IsolatedAsyncioTestCase):
    """The gate runs before identity is read, so a quiet room costs no round-trip."""

    def app(self) -> tuple:
        app = create_app()
        app.state.db = NoQueries()
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                      conversation_routing=True)
        app.state.live_routing = StaticRouting(Router(Catalog()))
        return app, app.state.db

    async def post(self, body, headers=None):
        app, database = self.app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            response = await api.post("/v1/converse", json=body,
                                      headers={"Authorization": "Bearer fixture", **(headers or {})})
        self.assertEqual(response.status_code, 200, response.text)
        return response, database

    async def test_a_silent_turn_queries_no_database(self):
        response, database = await self.post({"text": "um", "satellite_id": "assist_satellite.office"})
        self.assertTrue(response.json()["silent"])
        self.assertEqual(database.queries, 0)

    async def test_a_silent_stream_queries_no_database(self):
        response, database = await self.post({"text": "um", "satellite_id": "assist_satellite.office"},
                                            {"Accept": "text/event-stream"})
        done = events(response)[-1][1]
        self.assertTrue(done["silent"])
        self.assertFalse(done["continue_conversation"])
        self.assertEqual(database.queries, 0)


class MockSession:
    """A mock session: it counts what a turn asks the database for, and runs none of it."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    @asynccontextmanager
    async def connect(self):
        self.asked.append("connect")
        yield SimpleNamespace(execute=self._run, scalar=self._run, begin=self.connect)

    @asynccontextmanager
    async def begin(self):
        self.asked.append("begin")
        yield SimpleNamespace(execute=self._run, scalar=self._run)

    async def _run(self, statement, parameters=None):
        self.asked.append(str(statement))
        return SimpleNamespace(mappings=lambda: [])


class SilentTurnSessionTests(unittest.IsolatedAsyncioTestCase):
    """A quiet turn answers from the words alone, with the database untouched."""

    async def test_a_silent_turn_opens_no_session_at_all(self):
        app = create_app()
        session = MockSession()
        app.state.db = session
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                      conversation_routing=True)
        app.state.live_routing = StaticRouting(Router(Catalog()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            response = await api.post("/v1/converse", json={"text": "um", "satellite_id": "assist_satellite.office"},
                                      headers={"Authorization": "Bearer fixture"})
        self.assertTrue(response.json()["silent"])
        self.assertEqual(session.asked, [])


async def ignoring(*_):
    """A classifier that hears no request to the assistant in anything."""
    return ModelRoute(expert="generalist", capabilities=["general"], confidence=.9, ignore=True)


class DeferredRecallTests(unittest.IsolatedAsyncioTestCase):
    """What the household remembers is read only for a turn the router lets through."""

    def app(self, router) -> object:
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                      conversation_routing=True, tools_enabled=False)
        app.state.live_routing = StaticRouting(router)
        app.state.configured_tools = []
        return app

    async def converse(self, text: str, router) -> tuple[dict, list[str]]:
        """The reply, and the stages the turn's own trace recorded, in order."""
        app = self.app(router)
        read: list[str] = []
        spans: list[dict] = []

        async def store(engine, payload, recorded):
            spans.extend(recorded)
            return 7

        async def block(*args, **kwargs):
            read.append("person.context")
            return SimpleNamespace(text="", rule_ids=[])

        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "Sure."}}]})
        ))
        self.addAsyncCleanup(client.aclose)
        app.state.client = client
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", store),
                patch("biflok.conversation_settings.get", return_value=(ConversationSettings(), None)),
                patch.object(person_context, "block", block),
            ):
                response = await api.post("/v1/converse",
                                          json={"text": text, "satellite_id": "assist_satellite.office"},
                                          headers={"Authorization": "Bearer fixture"})
        self.assertEqual(response.status_code, 200, response.text)
        stages = [span["stage"] for span in spans]
        return response.json(), [stage for stage in stages if stage in {"memory.recall", "person.context"}]

    async def test_a_turn_the_router_silences_reads_no_memory(self):
        reply, read = await self.converse("So I'm using my time to portion and buy a great material.",
                                          Router(Catalog(), classifier=ignoring))
        self.assertTrue(reply["silent"])
        self.assertEqual(read, [])

    async def test_an_answered_turn_reads_both(self):
        reply, read = await self.converse("Tell me something about the ocean", Router(Catalog()))
        self.assertFalse(reply["silent"])
        self.assertEqual(read, ["memory.recall", "person.context"])
