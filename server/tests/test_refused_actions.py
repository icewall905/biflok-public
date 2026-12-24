"""A write that was refused is not a change nobody could confirm."""

import unittest

from biflok.tools.execution import refused


class RefusedTests(unittest.TestCase):
    def test_a_refusal_says_it_changed_nothing(self):
        self.assertTrue(refused({"ok": False, "outcome": "invalid", "error": {"code": "invalid", "message": "x"}}))
        self.assertTrue(refused({"conflict": True}))

    def test_an_unknown_result_stays_unverified(self):
        self.assertFalse(refused({"reason": "state_unconfirmed"}))
        self.assertFalse(refused({"ok": False, "error": {"code": "unavailable"}}))
        self.assertFalse(refused({"outcome": "error", "error": "timeout"}))
        self.assertFalse(refused(None))
