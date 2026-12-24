"""Turn 440 from the logs, replayed through the whole voice path.

The line was heard in a living room with the television on, and it was answered: the
model was asked, tools were offered, a hold update was generated and the answer was held
for a hand-off. It is a line of dialogue from a film. Nobody was talking to the
assistant, and nothing should have happened at all.
"""

import json
import time
import unittest
from unittest.mock import patch

import httpx

from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.conversation_settings import ConversationSettings
from biflok.routing.catalog import Catalog
from biflok.routing.engine import ModelRoute, Router
from biflok.routing.live import StaticRouting

# Nothing is asked or held, so it takes well under a second; a busy test machine has needed three.
SLOW_SECONDS = 6.0
TURN_440 = "Under or they're gonna get healed"


async def unsure(*_):
    """The classifier that heard turn 440: not for us, and not very sure of itself."""
    return ModelRoute(expert="generalist", capabilities=["general"], confidence=.4, ignore=True)


def events(response) -> list[tuple[str, dict]]:
    return [(kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


class Turn440Tests(unittest.IsolatedAsyncioTestCase):
    def app(self) -> object:
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
            conversation_routing=True, tools_enabled=True, web_search_url="https://search.test",
            tool_selection="all",
        )
        app.state.live_routing = StaticRouting(Router(Catalog(), classifier=unsure))
        app.state.configured_tools = []
        return app

    async def replay(self, headers: dict | None = None) -> tuple[httpx.Response, float]:
        """The turn, and how long the server took to be done with it."""
        app = self.app()

        def model(request: httpx.Request) -> httpx.Response:
            self.fail(f"a line of television reached the model: {request.content[:200]!r}")

        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        self.addAsyncCleanup(client.aclose)
        app.state.client = client
        started = time.monotonic()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation_settings.get", return_value=(ConversationSettings(), None)),
                patch("biflok.background.start") as background,
            ):
                response = await api.post("/v1/converse",
                                          json={"text": TURN_440, "satellite_id": "assist_satellite.living_room"},
                                          headers={"Authorization": "Bearer fixture", **(headers or {})})
        elapsed = time.monotonic() - started
        self.assertFalse(background.called, "nothing was handed off to the background")
        self.assertEqual(response.status_code, 200, response.text)
        return response, elapsed

    async def test_the_turn_is_silent_and_fast(self):
        response, elapsed = await self.replay()
        reply = response.json()
        self.assertTrue(reply["silent"])
        self.assertEqual(reply["text"], "", "the room heard nothing back")
        self.assertLess(elapsed, SLOW_SECONDS, f"the replay took {elapsed:.2f} s")

    async def test_the_stream_says_nothing_at_all(self):
        response, elapsed = await self.replay({"Accept": "text/event-stream"})
        heard = events(response)
        self.assertEqual([kind for kind, _ in heard], ["done"], "no delta, no hold, no hand-off")
        self.assertTrue(heard[-1][1]["silent"])
        self.assertFalse(heard[-1][1]["continue_conversation"])
        self.assertNotIn("task", heard[-1][1])
        self.assertLess(elapsed, SLOW_SECONDS, f"the replay took {elapsed:.2f} s")
