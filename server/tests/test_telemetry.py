"""The noise counters the overview reports: silence by reason, rescues, fallbacks and hand-offs."""

import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import db, telemetry
from biflok.agent_api import render_noise
from biflok.api import create_app
from biflok.config import Backend, Settings

TOKEN = "agent-fixture-token-for-the-noise-counters-0123456789"
AGENT = "/agent/api"
SATELLITE = "assist_satellite.office"


def turn(*, silent=None, reason=None, lane=None, classifier=None, tools=False, outcome="ok",
         speaker_status=None, satellite=SATELLITE, media_active=False):
    return {"id": 1, "silent": silent, "reason": reason, "lane": lane, "classifier": classifier,
            "tools": tools, "outcome": outcome, "speaker_status": speaker_status,
            "satellite": satellite, "media_active": media_active}


class RoutingCounterTests(unittest.TestCase):
    def test_silent_turns_are_counted_by_the_reason_that_silenced_them(self):
        counters = telemetry.routing_counters([
            turn(silent=True, lane="silent", reason="dialogue"),
            turn(silent=True, lane="silent", reason="classifier_ignore"),
            turn(silent=True, lane="silent", reason="dialogue"),
            turn(silent=True, lane="silent"),
            turn(silent=False, lane="tier1", reason="keyword"),
        ])
        self.assertEqual(counters["silent_turns"], 4)
        self.assertEqual(list(counters["silent_by_reason"].items()),
                         [("dialogue", 2), ("classifier_ignore", 1), ("unknown", 1)])

    def test_a_rescued_turn_is_one_the_classifier_would_have_silenced(self):
        counters = telemetry.routing_counters([
            turn(silent=False, lane="tier1", reason="keyword", classifier="rescued"),
            turn(silent=False, lane="tier2", reason="structured_router", classifier="selected"),
            turn(silent=True, lane="silent", reason="overlong_utterance", classifier="rescued"),
        ])
        self.assertEqual(counters["rescued_turns"], 1)

    def test_a_fallback_turn_is_counted_with_the_ones_that_used_tools(self):
        counters = telemetry.routing_counters([
            turn(silent=False, lane="tier1", reason="fallback", classifier="unavailable", tools=True),
            turn(silent=False, lane="tier1", reason="fallback", classifier="low_confidence"),
            turn(silent=False, lane="tier1", reason="keyword", tools=True),
        ])
        self.assertEqual((counters["fallback_turns"], counters["fallback_tool_turns"]), (2, 1))

    def test_a_hand_off_for_an_unidentified_speaker_is_counted(self):
        counters = telemetry.routing_counters([
            turn(outcome="handed_off"),
            turn(outcome="handed_off", speaker_status="unknown"),
            turn(outcome="handed_off", speaker_status="recognized"),
            turn(outcome="ok"),
        ])
        self.assertEqual(counters["unidentified_handoffs"], 2)

    def test_a_day_with_no_voice_turns_reports_zeroes(self):
        self.assertEqual(telemetry.routing_counters([]), {
            "silent_turns": 0, "silent_by_reason": {}, "rescued_turns": 0,
            "fallback_turns": 0, "fallback_tool_turns": 0, "unidentified_handoffs": 0,
        })


class FalseWakeTests(unittest.TestCase):
    def test_a_silent_turn_while_something_plays_is_a_false_wake_per_satellite(self):
        wakes = telemetry.false_wake_rate([
            turn(silent=True, reason="classifier_ignore", media_active=True),
            turn(silent=True, reason="classifier_ignore", media_active=True),
            turn(silent=True, reason="dialogue", satellite="assist_satellite.kitchen", media_active=True),
            turn(silent=True, reason="dialogue"),
            turn(silent=False, reason="keyword", media_active=True),
        ], hours=4)
        self.assertEqual(wakes, [
            {"satellite": SATELLITE, "turns": 2, "per_hour": 0.5},
            {"satellite": "assist_satellite.kitchen", "turns": 1, "per_hour": 0.25},
        ])

    def test_a_room_with_no_silence_while_playing_has_no_false_wakes(self):
        self.assertEqual(
            telemetry.false_wake_rate([turn(silent=False, reason="keyword", media_active=True)], hours=24), [])


class FallbackToolAlertTests(unittest.TestCase):
    def usage(self, turns, with_tools, hours=24):
        return {"hours": hours, "turns": turns, "with_tools": with_tools,
                "ratio": round(with_tools / turns, 4) if turns else 0.0}

    def test_a_clean_day_says_nothing(self):
        self.assertIsNone(telemetry.fallback_tool_warning(self.usage(20, 0)))
        self.assertIsNone(telemetry.fallback_tool_warning(self.usage(20, 4)))
        self.assertIsNone(telemetry.fallback_tool_warning(self.usage(5, 1)))

    def test_more_than_a_fifth_of_the_fallback_turns_using_tools_is_a_warning(self):
        self.assertEqual(
            telemetry.fallback_tool_warning(self.usage(10, 3)),
            "3 of 10 fallback voice turns used tools in the last 24 h (30%); the target is at most 20%.")

    def test_a_handful_of_turns_cannot_tell_a_trend(self):
        self.assertIsNone(telemetry.fallback_tool_warning(self.usage(4, 4)))
        self.assertIsNone(telemetry.fallback_tool_warning(self.usage(0, 0)))

    def test_the_alert_goes_to_the_deployment_topic(self):
        with patch.dict(os.environ, {telemetry.ALERT_URL: "http://ntfy.test", telemetry.ALERT_TOPIC: "biflok",
                                     telemetry.ALERT_TOKEN: ""}, clear=True):
            self.assertEqual(telemetry.alert_target(), ("http://ntfy.test", "biflok", None))
        with patch.dict(os.environ, {telemetry.ALERT_URL: "http://ntfy.test"}, clear=True):
            self.assertIsNone(telemetry.alert_target())


class WarnFallbackToolsTests(unittest.IsolatedAsyncioTestCase):
    async def warn(self, usage, publish):
        async def usage_of(engine, *, hours, scope, params):
            return usage

        with patch.object(telemetry, "fallback_tool_usage", usage_of):
            return await telemetry.warn_fallback_tools(object(), publish=publish)

    async def test_a_dirty_day_publishes_the_warning(self):
        published = []

        async def publish(message):
            published.append(message)
            return "sent", None

        report = await self.warn({"hours": 24, "turns": 10, "with_tools": 3, "ratio": 0.3}, publish)
        self.assertEqual(report["published"], ("sent", None))
        self.assertEqual(published, [telemetry.fallback_tool_warning({"hours": 24, "turns": 10,
                                                                     "with_tools": 3, "ratio": 0.3})])

    async def test_a_clean_day_publishes_nothing(self):
        published = []

        async def publish(message):
            published.append(message)
            return "sent", None

        report = await self.warn({"hours": 24, "turns": 10, "with_tools": 0, "ratio": 0.0}, publish)
        self.assertEqual(report, {"usage": {"hours": 24, "turns": 10, "with_tools": 0, "ratio": 0.0},
                                  "warning": None, "published": None})
        self.assertEqual(published, [])

    async def test_a_deployment_with_no_topic_logs_the_warning_instead(self):
        with patch.dict(os.environ, {}, clear=True), self.assertLogs("uvicorn.error", "WARNING") as logged:
            published = await telemetry.publish_warning("3 of 10 fallback voice turns used tools")
        self.assertEqual(published, ("skipped", None))
        self.assertIn("3 of 10 fallback voice turns used tools", "\n".join(logged.output))


class NoiseLineTests(unittest.TestCase):
    def test_the_text_overview_names_what_was_silenced_and_forgotten(self):
        line = render_noise({
            "silent_turns": 3, "silent_by_reason": {"dialogue": 2, "reaction": 1}, "rescued_turns": 1,
            "fallback_turns": 4, "fallback_tool_turns": 0, "unidentified_handoffs": 2,
        })
        self.assertEqual(line, "noise 24h: silent 3 (dialogue 2, reaction 1)  rescued 1"
                               "  fallback 4 with tools 0  unidentified hand-offs 2")

    def test_a_quiet_day_says_so(self):
        line = render_noise(telemetry.routing_counters([]))
        self.assertEqual(line, "noise 24h: silent 0  rescued 0  fallback 0 with tools 0"
                               "  unidentified hand-offs 0")

    def test_the_line_names_the_rooms_that_woke_on_their_own_television(self):
        line = render_noise({**telemetry.routing_counters([]), "false_wakes": [
            {"satellite": "assist_satellite.living_room", "turns": 6, "per_hour": 0.25},
        ]})
        self.assertTrue(line.endswith("  false wakes assist_satellite.living_room 6 (0.25/h)"), line)



@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class NoiseCounterQueryTests(unittest.IsolatedAsyncioTestCase):
    """The counters read from real turns, scoped to one run's own device marker."""

    async def asyncSetUp(self):
        self.app = create_app()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="service-key", agent_token=TOKEN, trace_retain_messages=True,
            primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))
        self.device = f"noise-fixture-{uuid4().hex[:8]}"
        self.turns = []
        await self.turn(silent=True, reason="dialogue")
        await self.turn(silent=True, reason="classifier_ignore")
        await self.turn(silent=True, reason="dialogue")
        await self.turn(silent=False, lane="tier1", reason="fallback", classifier="unavailable", tools=True,
                        first_audio_ms=1200)
        await self.turn(silent=False, lane="tier1", reason="keyword", first_audio_ms=800)
        await self.turn(silent=False, lane="tier1", reason="fallback", classifier="low_confidence")
        await self.turn(silent=False, lane="tier1", reason="keyword", classifier="rescued")
        await self.turn(silent=False, lane="tier1", reason="keyword", speaker_status="unknown",
                        outcome="handed_off")
        await self.turn(silent=False, lane="tier1", reason="keyword", speaker_status="recognized",
                        outcome="handed_off")
        await self.turn(silent=True, reason="classifier_ignore", media_active=True)
        # Neither of these is a voice turn of the last day.
        await self.turn(silent=True, reason="dialogue", satellite=None)
        await self.turn(silent=True, reason="dialogue", age_hours=25)

    async def asyncTearDown(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM turns WHERE turn_id = ANY(:turns)"), {"turns": self.turns})

    async def turn(self, *, silent, reason, lane=None, classifier=None, tools=False, outcome="ok",
                   speaker_status=None, satellite=SATELLITE, age_hours=0, media_active=False,
                   first_audio_ms=None):
        turn_id = uuid4()
        context = {"assistant_id": "mycroft", "device_id": self.device}
        if satellite:
            context["satellite_id"] = satellite
        if speaker_status:
            context["speaker"] = {"status": speaker_status}
        route = {"stage": "route.conversation", "lane": lane or ("silent" if silent else "tier1"),
                 "reason": reason}
        if classifier:
            route["classifier"] = classifier
        diagnostics = [route, {"stage": "route.gate", "media_active": media_active}]
        spans = [{"stage": "turn", "offset_ms": 0, "duration_ms": 120, "outcome": outcome}]
        if tools:
            spans.append({"stage": "tool.ha.state", "offset_ms": 10, "duration_ms": 15, "outcome": "read"})
        if first_audio_ms is not None:
            spans.append({"stage": "first_audio", "offset_ms": first_audio_ms, "duration_ms": first_audio_ms,
                          "outcome": "ok"})
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages, created_at)
                VALUES (:turn_id, 'stream', :outcome, 120, (SELECT min(id) FROM config_revisions),
                    CAST(:spans AS jsonb), CAST(:messages AS json), now() - make_interval(hours => :age))
            """), {"turn_id": turn_id, "outcome": outcome, "age": age_hours,
                   "spans": json.dumps(spans),
                   "messages": json.dumps({"input": f"{self.device} {reason}", "output": "Fixture reply",
                                           "silent": silent, "context": context,
                                           "diagnostics": diagnostics})})
        self.turns.append(turn_id)
        return turn_id

    async def counters(self) -> dict:
        return await telemetry.noise_counters(
            self.engine, hours=24, scope="messages::jsonb #>> '{context,device_id}' = :device",
            params={"device": self.device},
        )

    async def test_the_counters_cover_only_the_voice_turns_of_the_last_day(self):
        self.assertEqual(await self.counters(), {
            "silent_turns": 4,
            "silent_by_reason": {"classifier_ignore": 2, "dialogue": 2},
            "rescued_turns": 1,
            "fallback_turns": 2,
            "fallback_tool_turns": 1,
            "unidentified_handoffs": 1,
            "false_wakes": [{"satellite": SATELLITE, "turns": 1, "per_hour": 0.042}],
            "first_audio": [{"lane": "tier1", "turns": 2, "p50_ms": 1000.0, "p95_ms": 1180.0}],
        })

    async def test_a_day_of_fallback_turns_that_reach_for_tools_raises_the_warning(self):
        for index in range(5):
            await self.turn(silent=False, lane="tier1", reason="fallback", tools=index < 2)
        published = []

        async def publish(message):
            published.append(message)
            return "sent", None

        report = await telemetry.warn_fallback_tools(
            self.engine, scope="messages::jsonb #>> '{context,device_id}' = :device",
            params={"device": self.device}, publish=publish,
        )
        self.assertEqual(report["usage"], {"hours": 24, "turns": 7, "with_tools": 3, "ratio": 0.4286})
        self.assertEqual(published, ["3 of 7 fallback voice turns used tools in the last 24 h (43%); "
                                    "the target is at most 20%."])
        self.assertEqual(report["published"], ("sent", None))

    async def test_the_overview_reports_the_same_counters(self):
        response = await self.api.get(f"{AGENT}/overview", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["noise_24h"], await telemetry.noise_counters(self.engine, hours=24))
        self.assertGreaterEqual(response.json()["noise_24h"]["silent_turns"], 3)

        summary = await self.api.get(f"{AGENT}/overview?format=text", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertIn("noise 24h: silent ", summary.text)


if __name__ == "__main__":
    unittest.main()
