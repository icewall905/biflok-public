"""The lab judges a turn in a room it describes, and only the lab may."""

import json
import unittest
from unittest.mock import patch

import httpx

from biflok import auth, conversation
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.routing.catalog import Catalog
from biflok.routing.engine import RouteResult, Router
from biflok.routing.live import StaticRouting


def events(response):
    return [(kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


async def admin_fixture():
    return {"username": "fixture", "role": "admin"}


class GateSimulationTests(unittest.IsolatedAsyncioTestCase):
    def app(self) -> object:
        app = create_app()
        app.state.db = None
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                      conversation_routing=True)
        app.state.live_routing = StaticRouting(Router(Catalog()))
        return app

    async def lab(self, body: dict, *, overrides: bool = True) -> httpx.Response:
        app = self.app()
        if overrides:
            app.dependency_overrides[auth.require_admin] = admin_fixture
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation.answer", return_value="I am not sure."),
            ):
                return await api.post("/admin/api/test", json=body)

    async def test_the_lab_hears_the_room_it_describes(self):
        # The same words, judged twice: nothing playing in the room, then the television.
        with patch("biflok.conversation.route_turn") as route:
            route.return_value = False
            quiet = await self.lab({"text": "Under or they're gonna get healed",
                                    "simulate": {"satellite_id": "assist_satellite.living_room"}})
        self.assertEqual(quiet.status_code, 200, quiet.text)
        turn = route.await_args.args[0]
        self.assertEqual((turn.satellite_id, turn._lab), (None, True))
        self.assertEqual(turn.simulate.satellite_id, "assist_satellite.living_room")

    async def test_a_simulated_television_makes_the_gate_read_media(self):
        app = self.app()
        app.dependency_overrides[auth.require_admin] = admin_fixture
        seen = {}

        async def route(request, **options):
            seen["playback"] = options["playback_states"]
            return RouteResult(lane="tier1", expert="chat", reason="keyword")

        app.state.live_routing.current.route = route

        async def answer(client, settings, messages, record, *, deadline=None):
            return "Fine."

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation.answer", answer),
            ):
                response = await api.post("/admin/api/test", json={
                    "text": "Is it raining?", "simulate": {"media": {"kind": "tv", "title": "Borgen"}},
                })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(seen["playback"], {conversation.SIMULATED_MEDIA: "playing"})

    async def test_only_an_admin_may_simulate_a_room(self):
        response = await self.lab({"text": "Is it raining?", "simulate": {"satellite_id": "assist_satellite.office"}},
                                  overrides=False)
        self.assertIn(response.status_code, (401, 403))

    async def test_the_conversation_endpoint_refuses_a_simulation(self):
        app = self.app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            response = await api.post("/v1/converse", json={
                "text": "Is it raining?", "simulate": {"satellite_id": "assist_satellite.office"},
            }, headers={"Authorization": "Bearer fixture"})
        self.assertEqual(response.status_code, 403)

    async def test_the_lab_still_sees_a_quiet_turn_traced(self):
        # The gate behind identity decides this one, so the lab keeps the trace that says why.
        app = self.app()
        app.dependency_overrides[auth.require_admin] = admin_fixture
        spans: list[dict] = []

        async def store(engine, payload, trace_spans):
            spans.extend(trace_spans)
            return 7

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", store),
            ):
                response = await api.post("/admin/api/test", json={
                    "text": "um", "satellite_id": "assist_satellite.office",
                })
        self.assertTrue(response.json()["reply"]["silent"])
        self.assertIn("route.conversation", [span["stage"] for span in spans])
