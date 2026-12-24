"""When the person first heard something: the first_audio stage and its p50/p95 by lane."""

import json
import unittest
from unittest.mock import patch

import httpx

from biflok import telemetry
from biflok.api import create_app
from biflok.config import Backend, Settings


def events(response):
    return [(kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


class LatencyTests(unittest.TestCase):
    def test_the_percentile_interpolates_between_two_samples(self):
        self.assertEqual(telemetry.percentile([900.0], .95), 900.0)
        self.assertEqual(telemetry.percentile([100.0, 200.0], .5), 150.0)
        self.assertEqual(telemetry.percentile([100.0, 200.0, 300.0], .95), 290.0)

    def test_first_audio_is_reported_per_lane_and_ignores_a_silent_turn(self):
        lanes = telemetry.first_audio_latency([
            {"lane": "tier1", "first_audio_ms": 900.0},
            {"lane": "tier1", "first_audio_ms": 1100.0},
            {"lane": "tier0", "first_audio_ms": 400.0},
            {"lane": "silent", "first_audio_ms": None},
            {"lane": None, "first_audio_ms": 700.0},
        ])
        self.assertEqual(lanes, [
            {"lane": "tier0", "turns": 1, "p50_ms": 400.0, "p95_ms": 400.0},
            {"lane": "tier1", "turns": 2, "p50_ms": 1000.0, "p95_ms": 1090.0},
            {"lane": "unknown", "turns": 1, "p50_ms": 700.0, "p95_ms": 700.0},
        ])

    def test_a_day_with_no_voice_audio_reports_no_latency(self):
        self.assertEqual(telemetry.first_audio_latency([]), [])


class FirstAudioStageTests(unittest.IsolatedAsyncioTestCase):
    async def converse(self, body) -> list[dict]:
        app = create_app()
        app.state.db = None
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        saved = {}

        async def stream(client, settings, messages, record, *, deadline=None):
            yield "Owls can't move their eyes."

        async def save_trace(engine, trace, spans):
            saved["spans"] = spans
            return 7

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", side_effect=save_trace),
                patch("biflok.conversation.stream_answer", stream),
            ):
                response = await api.post("/v1/converse", json={"text": "Tell me about owls.", **body},
                                          headers={"Authorization": "Bearer fixture",
                                                   "Accept": "text/event-stream"})
        self.assertEqual(events(response)[-1][0], "done")
        return saved["spans"]

    async def test_a_voice_turn_records_the_first_chunk_the_person_hears(self):
        spans = await self.converse({"satellite_id": "assist_satellite.office"})
        stages = [span["stage"] for span in spans]
        self.assertIn("first_audio", stages)
        audio = next(span for span in spans if span["stage"] == "first_audio")
        self.assertGreaterEqual(audio["duration_ms"], 0)
        whole_turn = next(span["duration_ms"] for span in spans if span["stage"] == "turn")
        self.assertLessEqual(audio["duration_ms"], whole_turn)

    async def test_a_typed_turn_hears_nothing(self):
        stages = [span["stage"] for span in await self.converse({})]
        self.assertNotIn("first_audio", stages)
        self.assertIn("first_token", stages)


if __name__ == "__main__":
    unittest.main()
