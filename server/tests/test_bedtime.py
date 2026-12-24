"""A child after bedtime is answered softly, in a few words (U03)."""

from datetime import UTC, datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from biflok import conversation
from biflok.config import Backend, Settings
from biflok.conversation import BEDTIME_LINE, Turn, TurnTrace, bedtime
from biflok.conversation_settings import ConversationSettings, QuietHours
from biflok.identity import Principal

NIGHT = QuietHours(start="19:30", end="07:00")


class BedtimeClockTests(unittest.TestCase):
    def test_a_child_inside_the_window_on_the_household_clock(self):
        child = SimpleNamespace(kind="child")
        # 19:45 in Copenhagen is 18:45 UTC in December.
        evening = datetime(2026, 12, 10, 18, 45, tzinfo=UTC)
        self.assertTrue(bedtime(child, NIGHT, "Europe/Copenhagen", evening))
        self.assertFalse(bedtime(child, NIGHT, "UTC", evening))

    def test_the_window_wraps_past_midnight(self):
        child = SimpleNamespace(kind="child")
        self.assertTrue(bedtime(child, NIGHT, "UTC", datetime(2026, 12, 10, 3, 0, tzinfo=UTC)))
        self.assertFalse(bedtime(child, NIGHT, "UTC", datetime(2026, 12, 10, 7, 0, tzinfo=UTC)))

    def test_only_a_child_and_only_with_quiet_hours_set(self):
        late = datetime(2026, 12, 10, 23, 0, tzinfo=UTC)
        self.assertFalse(bedtime(SimpleNamespace(kind="adult"), NIGHT, "UTC", late))
        self.assertFalse(bedtime(SimpleNamespace(kind="child"), None, "UTC", late))
        self.assertFalse(bedtime(None, NIGHT, "UTC", late))


class BedtimePromptTests(unittest.IsolatedAsyncioTestCase):
    async def prepared(self, kind: str, satellite: str | None = "assist_satellite.kids_room"):
        said = Turn(text="Tell me a story", satellite_id=satellite)
        said._principal = Principal("lena", "recognized", "speaker_id", (), kind, True)
        state = SimpleNamespace(
            db=None, memory_encoder=None, client=None,
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
        )
        # A window that covers the whole day, so the test does not depend on the clock.
        always = ConversationSettings(quiet_hours=QuietHours(start="00:00", end="23:59"))
        trace = TurnTrace(retain_messages=True)
        with patch.object(conversation.db, "active_config",
                          return_value={"id": 1, "assistant_name": "Mycroft", "system_prompt": "Fixture."}), \
                patch.object(conversation.conversation_settings, "get", return_value=(always, None)):
            _, messages, _, _ = await trace.prepare(said, SimpleNamespace(app=SimpleNamespace(state=state)),
                                                    authenticated_ha=True)
        return said, messages, trace

    async def test_a_child_at_a_satellite_is_whispered_to(self):
        said, messages, trace = await self.prepared("child")
        self.assertTrue(said._quiet)
        self.assertIn(BEDTIME_LINE, messages[-1]["content"])
        self.assertIn({"stage": "bedtime", "person": "lena"}, trace.diagnostics)

    async def test_an_adult_is_answered_as_usual(self):
        said, messages, _ = await self.prepared("adult")
        self.assertFalse(said._quiet)
        self.assertNotIn(BEDTIME_LINE, messages[-1]["content"])

    async def test_a_typed_turn_has_no_speaker_to_turn_down(self):
        said, messages, _ = await self.prepared("child", satellite=None)
        self.assertFalse(said._quiet)
        self.assertNotIn(BEDTIME_LINE, messages[-1]["content"])

    def test_a_quiet_reply_carries_the_lower_volume(self):
        reply = conversation.Reply(turn_id="00000000-0000-0000-0000-000000000001", conversation_id=None,
                                   text="Sleep well.", volume=conversation.WHISPER_VOLUME)
        self.assertEqual(reply.model_dump()["volume"], .7)
