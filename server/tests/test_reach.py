"""Reach plans: per-kind channel order, fallbacks, and escalation when nobody answers."""

from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError
from sqlalchemy import text

from biflok import reach
from biflok.notify import ALL_SPEAKERS, SPEAKER, Route, plan_routes
from tests.test_notify import ChannelFixture

ANNOUNCE = "/api/services/assist_satellite/announce"
KITCHEN = "assist_satellite.kitchen"
OFFICE = "assist_satellite.office"


def rule(*steps: tuple[str, int]) -> reach.ReachRule:
    return reach.ReachRule.model_validate(
        {"steps": [{"channel": channel, "wait_minutes": wait} for channel, wait in steps]})


class PlanModelTests(unittest.TestCase):
    def test_a_rule_names_each_channel_once(self):
        with self.assertRaises(ValidationError):
            rule(("phone", 1), ("phone", 2))

    def test_waits_and_steps_are_bounded(self):
        with self.assertRaises(ValidationError):
            rule(("phone", reach.MAX_WAIT + 1))
        with self.assertRaises(ValidationError):
            reach.ReachRule(steps=[])

    def test_an_unknown_kind_or_channel_is_refused(self):
        with self.assertRaises(ValidationError):
            reach.ReachPlan.model_validate({"rules": {"birthday": {"steps": [{"channel": "phone"}]}}})
        with self.assertRaises(ValidationError):
            rule(("pager", 0))

    def test_an_unreadable_stored_plan_is_no_plan(self):
        self.assertEqual(reach.parse("not json"), reach.EMPTY)
        self.assertEqual(reach.parse({"rules": {"timer": {"steps": []}}}), reach.EMPTY)
        self.assertEqual(reach.parse(None), reach.EMPTY)

    def test_a_timer_rule_reads_as_escalation(self):
        self.assertEqual(
            reach.describe("timer", rule(("here", 2), ("matrix", 1), ("speakers", 0))),
            "First the speaker where I set it; no answer after 2 minutes: a Matrix message; "
            "no answer after 1 minute: every speaker in the house.",
        )

    def test_a_mail_rule_reads_as_fallback(self):
        self.assertEqual(
            reach.describe("mail_alert", rule(("matrix", 5), ("console", 0))),
            "First a Matrix message; if that cannot be delivered: the console inbox.",
        )

    def test_the_suggested_plan_is_valid_and_public(self):
        public = reach.public(reach.suggested())
        self.assertEqual(set(public["rules"]), {"timer", "reminder", "mail_alert", "health_message"})
        self.assertEqual([item["key"] for item in public["purposes"]], list(reach.PURPOSES))


class PlanRoutesTests(unittest.TestCase):
    def test_here_resolves_to_the_satellite_then_its_area(self):
        routes = plan_routes(rule(("here", 2), ("speakers", 0)),
                             {"kind": "timer", "origin_satellite": KITCHEN, "origin_area": "kitchen"},
                             [], None)
        self.assertEqual(routes, [Route(SPEAKER, KITCHEN, step=0), Route(SPEAKER, "kitchen", step=0),
                                  Route(SPEAKER, ALL_SPEAKERS, step=1)])

    def test_a_later_step_starts_from_reach_step(self):
        routes = plan_routes(rule(("here", 2), ("speakers", 0)),
                             {"kind": "timer", "origin_satellite": KITCHEN, "reach_step": 1}, [], None)
        self.assertEqual(routes, [Route(SPEAKER, ALL_SPEAKERS, step=1)])

    def test_an_unanswered_speaker_question_counts_as_the_room_step(self):
        routes = plan_routes(rule(("here", 2), ("speakers", 0)),
                             {"kind": "timer", "origin_satellite": KITCHEN,
                              "speaker_prompt_until": datetime.now(timezone.utc)}, [], None)
        self.assertEqual(routes, [Route(SPEAKER, ALL_SPEAKERS, step=1)])

    def test_a_step_with_no_channel_set_up_yields_nothing(self):
        self.assertEqual(plan_routes(rule(("phone", 0)), {"kind": "reminder"}, [], None), [])


class House:
    """A fake Home Assistant that records every call and answers yes."""

    def __init__(self, satellites=()):
        self.seen: list[tuple[str, str, dict]] = []
        self.satellites = list(satellites)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.seen.append((request.method, request.url.path, body))
        if request.method == "GET" and request.url.path == "/api/states":
            return httpx.Response(200, json=[{"entity_id": entity, "state": "idle"}
                                             for entity in self.satellites])
        return httpx.Response(200, json=[])

    def posts(self) -> list[tuple[str, dict]]:
        return [(path, body) for method, path, body in self.seen if method == "POST"]


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class EscalationTests(ChannelFixture):
    async def plan(self, rules: dict) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:person, 'reach_plan', CAST(:value AS jsonb), 'explicit', 1)
            """), {"person": self.owner, "value": json.dumps({"rules": rules})})

    async def reach_state(self, job_id: int) -> dict:
        async with self.engine.connect() as connection:
            return dict((await connection.execute(text("""
                SELECT notify_status, notify_channel, reach_step, reach_next_at, acknowledged_at
                FROM jobs WHERE id = :id
            """), {"id": job_id})).mappings().one())

    async def due_now(self, job_id: int) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE jobs SET reach_next_at = now() - interval '1 second' WHERE id = :id"
            ), {"id": job_id})

    async def test_an_unanswered_timer_moves_from_the_room_to_the_phone_then_stops(self):
        await self.enabled()
        await self.channel("ha_notify", "notify_phone", 0)
        await self.plan({"timer": {"steps": [{"channel": "here", "wait_minutes": 2},
                                             {"channel": "phone", "wait_minutes": 0}]}})
        job = await self.delivered(kind="timer", origin_satellite=KITCHEN)
        house = House([KITCHEN])

        counts = await self.send(house)
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(house.posts(), [(ANNOUNCE, {"entity_id": KITCHEN, "message": "Time's up!"})])
        state = await self.reach_state(job)
        self.assertEqual((state["notify_status"], state["reach_step"]), ("sent", 1))
        wait = state["reach_next_at"] - datetime.now(timezone.utc)
        self.assertTrue(timedelta(minutes=1) < wait <= timedelta(minutes=2), wait)

        # Not yet due: a second pass leaves it alone.
        house.seen.clear()
        self.assertEqual((await self.send(house))["sent"], 0)
        self.assertEqual(house.posts(), [])

        await self.due_now(job)
        self.assertEqual((await self.send(house))["sent"], 1)
        path, body = house.posts()[0]
        self.assertEqual(path, "/api/services/notify/notify_phone")
        self.assertTrue(body["message"].startswith("No answer yet. "), body)
        state = await self.reach_state(job)
        self.assertEqual((state["reach_step"], state["reach_next_at"]), (2, None))
        self.assertEqual(state["notify_channel"], "ha_notify:notify_phone")

    async def test_an_answered_timer_does_not_escalate(self):
        await self.enabled()
        await self.channel("ha_notify", "notify_phone", 0)
        await self.plan({"timer": {"steps": [{"channel": "here", "wait_minutes": 2},
                                             {"channel": "phone", "wait_minutes": 0}]}})
        job = await self.delivered(kind="timer", origin_satellite=KITCHEN)
        house = House([KITCHEN])
        await self.send(house)
        async with self.engine.begin() as connection:
            await connection.execute(text("UPDATE jobs SET acknowledged_at = now() WHERE id = :id"),
                                     {"id": job})
        await self.due_now(job)
        house.seen.clear()
        self.assertEqual((await self.send(house))["sent"], 0)
        self.assertEqual(house.posts(), [])

    async def test_a_step_that_cannot_deliver_passes_to_the_next_at_once(self):
        await self.enabled()
        await self.channel("ha_notify", "notify_phone", 0)
        # No Matrix channel is set up, so the plan's first step has nothing to send through.
        await self.plan({"reminder": {"steps": [{"channel": "matrix", "wait_minutes": 5},
                                                {"channel": "phone", "wait_minutes": 0}]}})
        job = await self.delivered()
        house = House()
        self.assertEqual((await self.send(house))["sent"], 1)
        self.assertEqual(house.posts()[0][0], "/api/services/notify/notify_phone")
        state = await self.reach_state(job)
        self.assertEqual((state["reach_step"], state["reach_next_at"]), (2, None))

    async def test_a_plan_replaces_the_older_priority_order(self):
        await self.enabled()
        await self.channel("ha_notify", "notify_phone", 0)
        await self.channel("ha_notify", "notify_tablet", 1)
        await self.plan({"reminder": {"steps": [{"channel": "console", "wait_minutes": 0}]}})
        job = await self.delivered()
        house = House()
        self.assertEqual((await self.send(house))["sent"], 1)
        self.assertEqual(house.posts(), [])
        self.assertEqual((await self.reach_state(job))["notify_channel"], "console:inbox")

    async def test_every_speaker_step_announces_on_the_whole_house(self):
        await self.enabled()
        await self.plan({"timer": {"steps": [{"channel": "here", "wait_minutes": 1},
                                             {"channel": "speakers", "wait_minutes": 0}]}})
        job = await self.delivered(kind="timer", origin_satellite=KITCHEN)
        house = House([KITCHEN, OFFICE])
        await self.send(house)
        await self.due_now(job)
        house.seen.clear()
        self.assertEqual((await self.send(house))["sent"], 1)
        self.assertEqual(sorted(body["entity_id"] for path, body in house.posts() if path == ANNOUNCE),
                         [KITCHEN, OFFICE])
        self.assertEqual((await self.reach_state(job))["notify_channel"], f"{SPEAKER}:{ALL_SPEAKERS}")

    async def test_a_plan_never_speaks_on_a_blocked_speaker(self):
        await self.enabled()
        await self.plan({"timer": {"steps": [{"channel": "here", "wait_minutes": 1},
                                             {"channel": "speakers", "wait_minutes": 0}]}})
        await self.delivered(kind="timer", origin_satellite=KITCHEN, origin_area="kitchen")
        house = House([KITCHEN, OFFICE])
        with patch("biflok.notify.public_home_assistant_sections",
                   AsyncMock(return_value=({}, {"blocklist": [KITCHEN]}))):
            self.assertEqual((await self.send(house))["sent"], 1)
        self.assertEqual([body for path, body in house.posts() if path == ANNOUNCE],
                         [{"entity_id": OFFICE, "message": "Time's up!"}])

    async def test_a_kind_nobody_can_answer_only_falls_back(self):
        await self.enabled()
        await self.channel("ha_notify", "notify_phone", 0)
        await self.plan({"intention": {"steps": [{"channel": "phone", "wait_minutes": 5},
                                                 {"channel": "console", "wait_minutes": 0}]}})
        job = await self.delivered(kind="intention", message="Check the oven")
        await self.send(House())
        state = await self.reach_state(job)
        self.assertEqual((state["notify_channel"], state["reach_next_at"]),
                         ("ha_notify:notify_phone", None))

    async def test_without_a_plan_routing_is_unchanged(self):
        await self.enabled()
        await self.channel("ha_notify", "notify_phone", 0)
        job = await self.delivered()
        await self.send(House())
        state = await self.reach_state(job)
        self.assertEqual((state["reach_step"], state["reach_next_at"]), (0, None))
        self.assertEqual(state["notify_channel"], "ha_notify:notify_phone")
