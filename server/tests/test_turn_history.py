"""The history a satellite turn is answered with: the room's own recent exchange."""

from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.continuity import Continuity
from biflok.conversation import HistoryMessage, Turn, TurnTrace, merged_history
from biflok.identity import Principal


def events(response):
    return [(kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


def ago(**age) -> str:
    return (datetime.now(UTC) - timedelta(**age)).isoformat()


class SatelliteHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def prompts(self, body) -> list[str]:
        """The conversation the model was given, as the user and assistant lines it saw."""
        app = create_app()
        app.state.db = None
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        seen: list[str] = []

        async def stream(client, settings, messages, record, *, deadline=None):
            seen.extend(message["content"].split("\n\n<speaker>")[0].split("\n\n<turn_context>")[0]
                        for message in messages[1:])
            yield "The oven is off."

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation.stream_answer", stream),
            ):
                response = await api.post("/v1/converse", json=body,
                                          headers={"Authorization": "Bearer fixture", "Accept": "text/event-stream"})
        self.assertEqual(events(response)[-1][0], "done")
        return seen

    async def test_a_satellite_keeps_the_exchange_the_room_is_in(self):
        seen = await self.prompts({
            "text": "Kitchen.", "satellite_id": "assist_satellite.kitchen",
            "history": [{"role": "user", "content": "Which room?", "sent_at": ago(seconds=20)},
                        {"role": "assistant", "content": "Which room is it?", "sent_at": ago(seconds=18)}],
        })
        self.assertEqual(seen, ["Which room?", "Which room is it?", "Kitchen."])

    async def test_a_satellite_keeps_no_exchange_from_ten_minutes_ago(self):
        seen = await self.prompts({
            "text": "Kitchen.", "satellite_id": "assist_satellite.kitchen",
            "history": [{"role": "user", "content": "Which room?", "sent_at": ago(minutes=10)},
                        {"role": "assistant", "content": "Which room is it?", "sent_at": ago(minutes=10)}],
        })
        self.assertEqual(seen, ["Kitchen."])

    async def test_a_typed_turn_keeps_the_whole_history_it_was_sent(self):
        seen = await self.prompts({
            "text": "The kitchen one.", "conversation_id": "c1",
            "history": [{"role": "user", "content": "Which room?", "sent_at": ago(minutes=30)},
                        {"role": "assistant", "content": "Which room is it?", "sent_at": ago(minutes=30)},
                        {"role": "user", "content": "The kitchen one?", "sent_at": ago(minutes=29)},
                        {"role": "assistant", "content": "The kitchen it is.", "sent_at": ago(minutes=28)}],
        })
        self.assertEqual(seen, ["Which room?", "Which room is it?", "The kitchen one?",
                                "The kitchen it is.", "The kitchen one."])


class ContinuityMergeTests(unittest.IsolatedAsyncioTestCase):
    """What Home Assistant sent and what this satellite remembers are one conversation."""

    def request(self):
        app = create_app()
        state = app.state
        state.db = None
        state.client = None
        state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        state.continuity = Continuity()
        return SimpleNamespace(app=app), state

    def test_the_same_exchange_is_said_once(self):
        self.assertEqual(merged_history(
            [{"role": "user", "content": "Which room?"}, {"role": "assistant", "content": "Which one?"}],
            [{"role": "user", "content": "Which room?"}, {"role": "assistant", "content": "Which one?"}],
        ), [{"role": "user", "content": "Which room?"}, {"role": "assistant", "content": "Which one?"}])

    async def test_a_satellite_keeps_its_own_exchange_beside_the_history_ha_sent(self):
        request, state = self.request()
        earlier = Turn(text="Which room?", satellite_id="assist_satellite.kitchen")
        earlier._principal = Principal("hugo", "recognized", "speaker_id", shared=True)
        state.continuity.remember(earlier, "Which room is it?")
        turn = Turn(text="Kitchen.", satellite_id="assist_satellite.kitchen",
                    history=[HistoryMessage(role="assistant", content="The kitchen light is on.")])
        turn._principal = Principal("hugo", "recognized", "speaker_id", shared=True)
        with patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}):
            revision, messages, preferences, weather = await TurnTrace().prepare(turn, request, authenticated_ha=True)
        self.assertEqual([message["content"].split("\n\n<speaker>")[0].split("\n\n<turn_context>")[0]
                          for message in messages[1:]],
                         ["The kitchen light is on.", "Which room?", "Which room is it?", "Kitchen."])
