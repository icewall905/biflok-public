"""The colony flags stay off unless a deployment sets the canonical BIFLOK_* key."""

import os
import unittest
from unittest.mock import patch

from biflok.config import Backend, Settings

ENV = {"BIFLOK_API_KEY": "fixture-key", "BIFLOK_PRIMARY_URL": "http://primary.test/v1",
       "BIFLOK_PRIMARY_MODEL": "fixture"}

FLAGS = {"BIFLOK_COLONY_PLANNING": "colony_planning",
         "BIFLOK_COLONY_EXECUTION": "colony_execution",
         "BIFLOK_COLONY_UI": "colony_ui",
         "BIFLOK_COLONY_LIVE_ACTIONS": "colony_live_actions"}
REJECTED = ["yes", "1", "maybe", "enabled", "SENTINEL-VALUE"]


def loaded(**flags: str) -> Settings:
    with patch.dict(os.environ, {**ENV, **flags}, clear=True):
        return Settings.from_env()


def constructed(**flags: bool) -> Settings:
    return Settings(api_key="fixture", primary=Backend(url="http://primary.test/v1", model="fixture"), **flags)


class ColonyFlagTests(unittest.TestCase):
    def test_defaults_are_false(self):
        self.assertFalse(any(getattr(constructed(), field) for field in FLAGS.values()))
        self.assertFalse(any(getattr(loaded(), field) for field in FLAGS.values()))

    def test_each_canonical_flag_turns_only_its_field_on(self):
        for key, field in FLAGS.items():
            with self.subTest(key=key):
                settings = loaded(**{key: "true"})
                for other_key, other_field in FLAGS.items():
                    self.assertIs(getattr(settings, other_field), other_field == field, other_key)

    def test_all_canonical_flags_together(self):
        settings = loaded(**dict.fromkeys(FLAGS, "true"))
        self.assertTrue(all(getattr(settings, field) for field in FLAGS.values()))

    def test_case_and_whitespace_are_accepted(self):
        for value in ["TRUE", "true", "  TRUE  ", "\tTrUe\n", "  tRuE"]:
            for key, field in FLAGS.items():
                with self.subTest(value=value, key=key):
                    self.assertIs(getattr(loaded(**{key: value}), field), True, field)

    def test_retired_flag_prefixes_do_not_enable_or_conflict(self):
        for key, field in FLAGS.items():
            suffix = key.removeprefix("BIFLOK_")
            for prefix in ("RETINUE_", "BIFOLK_"):
                with self.subTest(key=prefix + suffix):
                    self.assertIs(getattr(loaded(**{prefix + suffix: "true"}), field), False, field)
            self.assertIs(getattr(loaded(**{key: "true", "RETINUE_" + suffix: "false",
                                           "BIFOLK_" + suffix: "false"}), field), True, field)

    def test_invalid_values_name_the_key_never_the_value(self):
        for key in FLAGS:
            for value in ["", "   ", *REJECTED]:
                with self.subTest(key=key, value=value):
                    with self.assertRaises(ValueError) as caught:
                        loaded(**{key: value})
                    self.assertEqual(str(caught.exception), f"Invalid {key}: expected true or false")
                    if value.strip():
                        self.assertNotIn(value.casefold(), str(caught.exception).casefold())
