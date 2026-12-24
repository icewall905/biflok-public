"""A like or dislike is kept as the thing itself, so it never reads twice."""

import unittest

from biflok.rules import NewRule, confirmation, plain


class PlainTests(unittest.TestCase):
    def test_the_subject_and_verb_are_dropped(self):
        cases = [
            ("like", "Hugo likes pizza.", "pizza"),
            ("like", "I really love Danish films", "Danish films"),
            ("like", "loves jazz", "jazz"),
            ("dislike", "She doesn't like olives.", "olives"),
            ("dislike", "hates mushrooms", "mushrooms"),
        ]
        for kind, said, kept in cases:
            with self.subTest(said=said):
                self.assertEqual(plain(kind, said), kept)

    def test_the_thing_itself_is_left_alone(self):
        for kind, said in (("like", "pizza"), ("like", "Ice cream"), ("like", "Star Wars"),
                           ("do", "answer in Danish"), ("style", "Keep it short")):
            with self.subTest(said=said):
                self.assertEqual(plain(kind, said), said)

    def test_turn_448_confirms_once(self):
        self.assertEqual(confirmation("like", "Hugo likes pizza."), "Okay, I'll remember that you like pizza.")

    def test_a_new_rule_stores_the_plain_text(self):
        rule = NewRule(person_key="hugo", kind="like", text="Hugo likes pizza.")
        self.assertEqual(rule.text, "pizza")
