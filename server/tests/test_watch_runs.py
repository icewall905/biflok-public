"""Change detection: what a run of a watch means for the person who asked for it."""

import json
import unittest
from datetime import datetime, timezone

from biflok import agent_runs
from biflok.watch_runs import Decision, decide, facts_hash, hint_matches, notification_message
from biflok.watches import Watch

NOW = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)


def report(text: str, outcome: str = "ok") -> dict:
    """One run's answer as the worker reads it."""
    answer = agent_runs.digest(text)
    return {**answer, "outcome": agent_runs.run_outcome(outcome, answer), "trace_id": None}


def answered(status: str = "No Qwen4 release yet.", *, facts: dict | None = None,
             notify: bool = True, message: str | None = None) -> dict:
    return report(json.dumps({
        "status": status, "key_facts": {"release": "none"} if facts is None else facts,
        "notify": notify, "message": status if message is None else message,
    }))


def watch(**overrides) -> Watch:
    return Watch.model_validate({
        "id": 1, "person_key": "fixture-owner", "title": "Qwen4 release",
        "instruction": "Check Hugging Face for a Qwen4 27B release", "tools": ["hf.search_models"],
        "condition": "change", "state": {}, "created_at": NOW, "updated_at": NOW, **overrides,
    })


def after(subject: Watch, decision: Decision) -> Watch:
    """The watch as it stands after a run, so the next run compares with what it stored."""
    return subject.model_copy(update={"state": decision.state})


class FactsHashTests(unittest.TestCase):
    def test_the_same_facts_hash_the_same_however_they_are_written(self):
        self.assertEqual(facts_hash({"a": 1, "b": {"c": 2}}), facts_hash({"b": {"c": 2}, "a": 1}))
        self.assertEqual(facts_hash({"a": 1}), facts_hash({"a": 1}))
        self.assertNotEqual(facts_hash({"a": 1}), facts_hash({"a": 2}))
        self.assertNotEqual(facts_hash({}), facts_hash(None))

    def test_a_hint_is_looked_for_without_case_in_the_message_or_the_facts(self):
        self.assertTrue(hint_matches("27B", "Qwen4 27B is out.", {}))
        self.assertTrue(hint_matches("27b", "Qwen4", {"model": "Qwen4-27B"}))
        self.assertTrue(hint_matches(" sold out ", "", {"status": "Sold Out"}))
        self.assertFalse(hint_matches("27B", "Qwen4 1.5B is out.", {"model": "Qwen4-1.5B"}))
        self.assertFalse(hint_matches(None, "Qwen4 27B is out.", {}))
        self.assertFalse(hint_matches("  ", "Qwen4 27B is out.", {}))


class ChangeTests(unittest.TestCase):
    def test_goal_already_reached_is_reported_on_the_first_run(self):
        decision = decide(watch(), answered("Qwen4 27B was released.", facts={"release": "27B"}))
        self.assertTrue(decision.notify)

    def test_budget_exhaustion_preserves_the_previous_facts_and_sends_nothing(self):
        previous = {"facts_hash": "previous", "facts": {"release": "none"}}
        decision = decide(watch(state=previous, condition="always"), {"outcome": "budget_exceeded"})
        self.assertFalse(decision.notify)
        self.assertEqual(decision.state, previous)

    def test_the_first_run_records_the_baseline_and_says_nothing(self):
        decision = decide(watch(), answered())
        self.assertFalse(decision.notify)
        self.assertFalse(decision.changed)
        self.assertEqual(decision.reason, "baseline")
        self.assertEqual(decision.state["facts_hash"], facts_hash({"release": "none"}))
        self.assertEqual(decision.state["facts"], {"release": "none"})
        self.assertEqual(decision.state["last_status"], "No Qwen4 release yet.")
        self.assertIsNone(decision.state["notified_hash"])

    def test_an_unchanged_repeat_is_not_news(self):
        subject = watch()
        baseline = decide(subject, answered())
        repeat = decide(after(subject, baseline), answered())
        self.assertFalse(repeat.notify)
        self.assertFalse(repeat.changed)
        self.assertEqual(repeat.reason, "unchanged")
        self.assertEqual(repeat.state["facts_hash"], baseline.state["facts_hash"])

    def test_changed_facts_are_news_when_the_model_asks_to_tell(self):
        subject = watch()
        baseline = decide(subject, answered())
        answer = answered("Qwen4 27B is out.", facts={"release": "27B"}, notify=True,
                          message="Qwen4 27B was released today.")
        decision = decide(after(subject, baseline), answer)
        self.assertTrue(decision.notify)
        self.assertTrue(decision.changed)
        self.assertEqual(decision.reason, "changed")
        self.assertEqual(decision.state["notified_hash"], decision.state["facts_hash"])

    def test_changed_facts_the_model_keeps_quiet_stay_quiet(self):
        subject = watch()
        baseline = decide(subject, answered())
        decision = decide(after(subject, baseline), answered(
            "Still just a rumour.", facts={"release": "rumour"}, notify=False))
        self.assertFalse(decision.notify)
        self.assertTrue(decision.changed)
        self.assertEqual(decision.reason, "not news")

    def test_always_tells_the_person_after_every_answer(self):
        subject = watch(condition="always")
        first = decide(subject, answered())
        self.assertTrue(first.notify)
        self.assertEqual(first.reason, "always")
        second = decide(after(subject, first), answered())
        self.assertTrue(second.notify)
        self.assertFalse(second.changed)

    def test_a_match_fires_once_for_the_same_facts(self):
        subject = watch(condition="match", match_hint="a 27B checkpoint")
        baseline = decide(subject, answered())
        self.assertFalse(baseline.notify)
        matched = decide(after(subject, baseline), answered(
            "A Qwen4 checkpoint appeared.", facts={"model": "Qwen4-27B", "tag": "checkpoint"},
            message="A 27B checkpoint is on the hub."))
        self.assertTrue(matched.notify)
        self.assertEqual(matched.reason, "matched")
        again = decide(after(subject, matched), answered(
            "A Qwen4 checkpoint appeared.", facts={"model": "Qwen4-27B", "tag": "checkpoint"},
            message="A 27B checkpoint is on the hub."))
        self.assertFalse(again.notify)
        self.assertEqual(again.reason, "already told")
        # New facts that still match the hint are worth one more word.
        changed = decide(after(subject, again), answered(
            "A second checkpoint appeared.", facts={"model": "Qwen4-27B-awq", "tag": "checkpoint"},
            message="A 27B checkpoint is up again."))
        self.assertTrue(changed.notify)
        self.assertEqual(changed.reason, "matched")

    def test_a_match_that_never_appears_is_never_announced(self):
        subject = watch(condition="match", match_hint="sold out")
        baseline = decide(subject, answered())
        decision = decide(after(subject, baseline), answered("Still available.", facts={"stock": "in"}))
        self.assertFalse(decision.notify)
        self.assertEqual(decision.reason, "no match")

    def test_a_run_that_failed_has_nothing_to_announce(self):
        for condition in ("change", "always", "match"):
            with self.subTest(condition=condition):
                subject = watch(condition=condition, match_hint="27B")
                baseline = decide(subject, answered())
                broken = decide(after(subject, baseline), answered(
                    "Qwen4 27B is out.", facts={"model": "Qwen4-27B"}, notify=True))
                self.assertTrue(broken.notify, condition)
                failed = {"summary": agent_runs.UNAVAILABLE, "status": "", "facts": {},
                          "changed": False, "notify": True, "message": "", "structured": False,
                          "outcome": "failed", "trace_id": None}
                decision = decide(after(subject, baseline), failed)
                self.assertFalse(decision.notify)
                self.assertEqual(decision.reason, "failed")


class MalformedAnswerTests(unittest.TestCase):
    def test_an_answer_that_ignores_the_shape_is_a_failed_run_with_nothing_to_say(self):
        truncated = report('{"status": "Qwen4 27B is out", "key_facts": {"model": "Qwen4-27B"')
        self.assertFalse(truncated["structured"])
        self.assertEqual(truncated["outcome"], "failed")
        self.assertFalse(truncated["notify"])
        self.assertEqual(truncated["summary"], '{"status": "Qwen4 27B is out", "key_facts": {"model": "Qwen4-27B"')

        subject = watch(condition="always")
        baseline = decide(subject, answered())
        decision = decide(after(subject, baseline), truncated)
        self.assertFalse(decision.notify)
        self.assertEqual(decision.reason, "failed")
        # The empty facts of an unreadable answer are not a change either.
        self.assertFalse(decision.changed)

    def test_a_model_that_could_not_be_reached_is_a_failed_run(self):
        unreachable = report(agent_runs.UNAVAILABLE, outcome="model_error")
        self.assertEqual(
            (unreachable["structured"], unreachable["outcome"], unreachable["notify"]),
            (False, "failed", False),
        )


class NotificationMessageTests(unittest.TestCase):
    """A notification is the answer's words; a tool call the model wrote as text is not."""

    def test_tool_markup_never_becomes_a_message(self):
        markup = "<tool_call>\n<function=collect_subagents>\n</function>\n</tool_call>"
        self.assertEqual(notification_message(watch(), {"message": markup}), "")
        self.assertEqual(notification_message(watch(), {"summary": markup}), "")
        self.assertEqual(notification_message(watch(), {"message": markup + "Qwen4 27B is out."}),
                         "Qwen4 27B is out.")

    def test_a_run_without_words_still_names_the_watch(self):
        self.assertEqual(notification_message(watch(), {}), "Qwen4 release")


if __name__ == "__main__":
    unittest.main()
