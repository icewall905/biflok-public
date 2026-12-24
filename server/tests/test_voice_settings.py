"""The voice settings one task adds, and the ranges they accept."""

import unittest

from pydantic import ValidationError

from biflok.conversation_settings import ConversationSettings, ConversationUpdate, QuietHours


class DefaultsTests(unittest.TestCase):
    def test_todays_behaviour_is_the_default(self):
        settings = ConversationSettings()
        self.assertEqual(settings.classifier_min_confidence, 0.55)
        self.assertEqual(settings.addressed_threshold, 0.5)
        self.assertEqual(settings.media_addressed_threshold, 0.7)
        self.assertEqual(settings.voice_unidentified_tool_rounds, 3)
        self.assertTrue(settings.confirm_same_place_unidentified)
        self.assertEqual(settings.presumed_identity_seconds, 90)
        self.assertEqual(settings.ambient_areas, {})
        self.assertEqual(settings.followup_window_media_seconds, 5)
        self.assertIsNone(settings.quiet_hours)
        self.assertFalse(settings.gate_earcon)
        self.assertFalse(settings.daily_fun_fact)
        self.assertFalse(settings.speculative_prefill)

    def test_the_payload_carries_every_new_field(self):
        payload = ConversationUpdate().model_dump()
        for field in ("classifier_min_confidence", "addressed_threshold", "media_addressed_threshold",
                      "voice_unidentified_tool_rounds", "confirm_same_place_unidentified",
                      "presumed_identity_seconds", "ambient_areas", "followup_window_media_seconds",
                      "quiet_hours", "gate_earcon", "daily_fun_fact", "speculative_prefill"):
            self.assertIn(field, payload)

    def test_the_settings_survive_a_round_trip_through_the_row(self):
        settings = ConversationSettings(ambient_areas={"assist_satellite.kitchen": ["kitchen", "dining"]},
                                        quiet_hours=QuietHours(start="23:00", end="06:30"),
                                        gate_earcon=True, speculative_prefill=True)
        again = ConversationSettings.model_validate(settings.model_dump())
        self.assertEqual(again, settings)


class RangeTests(unittest.TestCase):
    def test_the_classifier_floor_is_clamped(self):
        self.assertEqual(ConversationSettings(classifier_min_confidence=0.3).classifier_min_confidence, 0.3)
        for value in (0.29, 0.91):
            with self.assertRaises(ValidationError):
                ConversationSettings(classifier_min_confidence=value)

    def test_the_addressed_thresholds_are_clamped(self):
        self.assertEqual(ConversationSettings(addressed_threshold=0.2).addressed_threshold, 0.2)
        self.assertEqual(ConversationSettings(media_addressed_threshold=0.95).media_addressed_threshold, 0.95)
        with self.assertRaises(ValidationError):
            ConversationSettings(addressed_threshold=0.1)
        with self.assertRaises(ValidationError):
            ConversationSettings(media_addressed_threshold=0.96)

    def test_the_unknown_speaker_budget_is_clamped(self):
        self.assertEqual(ConversationSettings(voice_unidentified_tool_rounds=0).voice_unidentified_tool_rounds, 0)
        for value in (-1, 9):
            with self.assertRaises(ValidationError):
                ConversationSettings(voice_unidentified_tool_rounds=value)

    def test_presumed_identity_is_clamped(self):
        self.assertEqual(ConversationSettings(presumed_identity_seconds=300).presumed_identity_seconds, 300)
        for value in (-1, 301):
            with self.assertRaises(ValidationError):
                ConversationSettings(presumed_identity_seconds=value)

    def test_the_follow_up_window_is_clamped(self):
        self.assertEqual(ConversationSettings(followup_window_media_seconds=30).followup_window_media_seconds, 30)
        for value in (-1, 31):
            with self.assertRaises(ValidationError):
                ConversationSettings(followup_window_media_seconds=value)

    def test_quiet_hours_want_a_time_on_the_clock(self):
        self.assertEqual(QuietHours(start="00:00", end="23:59").start, "00:00")
        with self.assertRaises(ValidationError):
            QuietHours(start="24:00")
        with self.assertRaises(ValidationError):
            QuietHours(end="7:00")

    def test_an_ambient_area_wants_a_satellite_and_rooms(self):
        settings = ConversationSettings(ambient_areas={"assist_satellite.kitchen": ["kitchen"]})
        self.assertEqual(settings.ambient_areas["assist_satellite.kitchen"], ["kitchen"])
        with self.assertRaises(ValidationError):
            ConversationSettings(ambient_areas={"": ["kitchen"]})
