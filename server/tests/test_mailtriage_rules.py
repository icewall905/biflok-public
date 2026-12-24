"""The pre-model rules of a profile (MT-12, 03 §3.4).

``validate_rules`` refuses what would make the poller hang or mis-decide: more than
:data:`rules.MAX_RULES` rules, an unknown ``then``, a regex that does not compile, and a
catastrophic one such as ``(a+)+$``. ``evaluate`` tries the rules in order and returns the
first hit; the sender glob is lowercased and the subject is clipped to 1 000 chars. A bad
regex on the way through is skipped, never raised. Nothing here touches a network.
"""

from __future__ import annotations

import re
import time
import unittest

from biflok.mailtriage import rules
from biflok.mailtriage.models import ExtractedMail, Rule


def rule(match: dict, then: str = "not_important") -> dict:
    return {"match": match, "then": then}


def mail(from_addr: str | None = None, subject: str = "") -> ExtractedMail:
    return ExtractedMail(from_addr=from_addr, subject=subject[:998])


class GlobTests(unittest.TestCase):
    def test_a_domain_glob_matches_the_sender(self):
        profiles = [Rule.model_validate(rule({"from": "*@bank.dk"}, "important"))]
        self.assertEqual(rules.evaluate(profiles, mail("Alerts@Bank.DK", "x")), (0, "important"))

    def test_another_domain_does_not_match(self):
        profiles = [Rule.model_validate(rule({"from": "*@bank.dk"}, "important"))]
        self.assertIsNone(rules.evaluate(profiles, mail("a@other.dk", "x")))

    def test_a_missing_sender_never_matches_a_glob(self):
        profiles = [Rule.model_validate(rule({"from": "*"}, "important"))]
        self.assertIsNone(rules.evaluate(profiles, mail(None, "x")))

    def test_the_pattern_is_lowercased_too(self):
        profiles = [Rule.model_validate(rule({"from": "NEWS@Shop.example"}, "not_important"))]
        self.assertEqual(rules.evaluate(profiles, mail("news@shop.example")), (0, "not_important"))


class RegexTests(unittest.TestCase):
    def test_a_subject_regex_matches(self):
        profiles = [Rule.model_validate(rule({"subject_regex": "(?i)newsletter"}, "not_important"))]
        self.assertEqual(rules.evaluate(profiles, mail("a@b", "Weekly NEWSLETTER")), (0, "not_important"))

    def test_evaluate_clips_the_subject_to_1000_chars(self):
        # The model caps its own subject, so a longer one is built without validation.
        long_subject = "x" * rules.PROBE_CHARS + "tail"
        assert len(long_subject) > rules.PROBE_CHARS
        clipped_mail = ExtractedMail.model_construct(subject=long_subject)
        profiles = [Rule.model_validate(rule({"subject_regex": "tail$"}, "important"))]
        self.assertIsNone(rules.evaluate(profiles, clipped_mail))
        inside = ExtractedMail.model_construct(subject="x" * (rules.PROBE_CHARS - 4) + "tail")
        self.assertEqual(rules.evaluate(profiles, inside), (0, "important"))

    def test_the_plan_example_rule_round_trips(self):
        profiles = [Rule.model_validate(rule({"from": "*@bank.dk"}, "important"))]
        self.assertEqual(profiles[0].match.from_, "*@bank.dk")

    def test_compiled_rules_evaluate_the_same(self):
        profile = Rule.model_validate(rule({"subject_regex": "invoice"}, "important"))
        ready = rules._compiled([profile])
        self.assertEqual(rules.evaluate(ready, mail("a@b", "Your invoice")), (0, "important"))


class AdversarialSubjectTests(unittest.TestCase):
    def test_a_rejected_alternation_never_hangs_evaluation(self):
        # A malicious pattern that slipped into a stored profile (validation bypassed) still
        # cannot hang evaluation: the main-thread deadline stops it and returns no match.
        pattern = "^(x|xx)+y$"
        unsafe = Rule.model_construct(
            match=Rule.model_validate(rule({"subject_regex": "x"})).match.model_copy(
                update={"subject_regex": pattern}
            ),
            then="important",
        )
        entry = rules.Compilable(unsafe, regex=re.compile(pattern))
        started = time.perf_counter()
        self.assertIsNone(rules.evaluate([entry], mail("a@b", "x" * rules.PROBE_CHARS)))
        self.assertLess((time.perf_counter() - started) * 1000, 500)

    def test_the_evaluation_deadline_stops_a_backtracking_pattern(self):
        # A slow pattern run in-process under the timer returns no match when the timer
        # fires; it never hangs the caller.
        pattern = "^(x|xx)+y$"
        compiled = re.compile(pattern)
        started = time.perf_counter()
        self.assertFalse(rules._search_timed(compiled, "x" * rules.PROBE_CHARS))
        self.assertLess((time.perf_counter() - started) * 1000, 1_000)


class GuardProcessTests(unittest.TestCase):
    def test_a_probe_over_the_per_probe_limit_is_refused(self):
        # ``REGEX_TIMEOUT_MS`` is enforced per probe even when the whole budget is larger.
        message = rules._run_probes("(a|b|ab)*c", rules.VALIDATION_BUDGET_MS)
        self.assertIsNotNone(message)
        self.assertIn(str(rules.REGEX_TIMEOUT_MS), message)
        self.assertIn("backtracks", message)

    def test_a_crashing_helper_is_not_treated_as_safe(self):
        from types import SimpleNamespace

        original = rules._RUN_HELPER
        calls = []

        def crashing(*_args, **_kwargs):
            calls.append(True)
            return SimpleNamespace(returncode=1, stdout="", stderr="boom")

        rules._RUN_HELPER = crashing
        try:
            self.assertIsNotNone(rules._run_probes("a+$", rules.VALIDATION_BUDGET_MS))
        finally:
            rules._RUN_HELPER = original
        self.assertTrue(calls)

    def test_an_empty_output_from_a_clean_exit_is_not_safe(self):
        from types import SimpleNamespace

        original = rules._RUN_HELPER
        rules._RUN_HELPER = lambda *_a, **_k: SimpleNamespace(returncode=0, stdout="", stderr="")
        try:
            self.assertIsNotNone(rules._run_probes("a+$", rules.VALIDATION_BUDGET_MS))
        finally:
            rules._RUN_HELPER = original


class OffMainThreadTests(unittest.TestCase):
    def test_regex_rules_are_refused_off_the_main_thread(self):
        # No signal timer can reach a worker thread, so a regex rule never runs there; a
        # catastrophic pattern must not hang. The glob rules still work.
        import threading

        pattern = "(m|n|mn)*q"
        entry = rules.Compilable(
            Rule.model_validate(rule({"subject_regex": pattern}, "important")),
            regex=re.compile(pattern),
        )
        glob_rule = Rule.model_validate(rule({"from": "*@bank.dk"}, "important"))
        result: dict = {}

        def run() -> None:
            started = time.perf_counter()
            result["decision"] = rules.evaluate([entry], mail("a@b", "m" * rules.PROBE_CHARS))
            result["glob"] = rules.evaluate([glob_rule], mail("x@bank.dk"))
            result["elapsed"] = (time.perf_counter() - started) * 1000

        worker = threading.Thread(target=run)
        worker.start()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive(), "evaluate hung a worker thread")
        self.assertIsNone(result["decision"])
        self.assertEqual(result["glob"], (0, "important"))
        self.assertLess(result["elapsed"], 1_000)


class OrderTests(unittest.TestCase):
    def test_the_first_matching_rule_wins(self):
        profiles = [
            Rule.model_validate(rule({"from": "*@bank.dk"}, "ask_model")),
            Rule.model_validate(rule({"from": "*@bank.dk"}, "important")),
        ]
        self.assertEqual(rules.evaluate(profiles, mail("x@bank.dk")), (0, "ask_model"))

    def test_a_later_rule_is_used_when_the_first_does_not_match(self):
        profiles = [
            Rule.model_validate(rule({"from": "*@bank.dk"}, "ask_model")),
            Rule.model_validate(rule({"subject_regex": "(?i)newsletter"}, "not_important")),
        ]
        self.assertEqual(rules.evaluate(profiles, mail("a@b", "Newsletter")), (1, "not_important"))

    def test_no_match_is_none(self):
        self.assertIsNone(rules.evaluate([], mail("a@b", "hello")))


class ValidateTests(unittest.TestCase):
    def test_a_valid_list_has_no_errors(self):
        checked = [
            rule({"from": "*@bank.dk"}, "important"),
            rule({"subject_regex": "(?i)newsletter"}, "not_important"),
        ]
        self.assertEqual(rules.validate_rules(checked), [])

    def test_models_are_accepted(self):
        profiles = [Rule.model_validate(rule({"from": "a@b"}, "ask_model"))]
        self.assertEqual(rules.validate_rules(profiles), [])

    def test_an_invalid_regex_reports_its_index(self):
        checked = [
            rule({"from": "a@b"}, "important"),
            rule({"subject_regex": "(unclosed"}),
        ]
        errors = rules.validate_rules(checked)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].index, 1)
        self.assertIn("does not compile", errors[0].message)

    def test_a_catastrophic_pattern_is_rejected_quickly(self):
        started = time.perf_counter()
        errors = rules.validate_rules([rule({"subject_regex": "(a+)+$"})])
        self.assertLess((time.perf_counter() - started) * 1000, 1_000)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].index, 0)
        self.assertIn("unsafe", errors[0].message)

    def test_quantified_alternation_is_refused(self):
        # ``^(x|xx)+y$`` passes the all-a probe and hangs on 1 000 x; it must be refused.
        errors = rules.validate_rules([rule({"subject_regex": "^(x|xx)+y$"})])
        self.assertEqual([e.index for e in errors], [0])
        self.assertIn("unsafe", errors[0].message)

    def test_a_safe_anchored_pattern_is_accepted(self):
        self.assertEqual(rules.validate_rules([rule({"subject_regex": "^(ab|cd)+$"})]), [])

    def test_safe_repeats_and_literals_are_accepted(self):
        for pattern in ("^(ab|cd)+$", "(?:a|b)+$x", "(?i)newsletter", "a+$"):
            self.assertEqual(rules.validate_rules([rule({"subject_regex": pattern})]), [], pattern)

    def test_star_star_is_also_catastrophic(self):
        errors = rules.validate_rules([rule({"subject_regex": "(a*)*"})])
        self.assertEqual([e.index for e in errors], [0])
        self.assertIn("unsafe", errors[0].message)

    def test_an_atomic_group_does_not_crash_the_guard(self):
        # ATOMIC_GROUP's argument is the subpattern itself; the walk must not misread it.
        self.assertEqual(rules.validate_rules([rule({"subject_regex": "(?>a)b"})]), [])

    def test_a_slow_pattern_escaping_the_static_screen_is_stopped_by_the_probe(self):
        # ``(a|b|ab)*c`` looks safe to the static walk (every branch consumes characters) but
        # backtracks badly on a run of all-a: the in-helper deadline must stop it.
        pattern = "(a|b|ab)*c"
        self.assertIsNone(rules._static_problem(pattern))
        started = time.perf_counter()
        errors = rules.validate_rules([rule({"subject_regex": pattern})])
        elapsed_ms = (time.perf_counter() - started) * 1000
        self.assertEqual([e.index for e in errors], [0])
        self.assertIn("backtracks", errors[0].message)
        self.assertLess(elapsed_ms, rules.GUARD_SECONDS * 1000)

    def test_many_slow_patterns_share_one_budget(self):
        # Ten slow-but-accepted patterns cannot add up to ten probe deadlines (600+ ms): the
        # whole call is bounded by VALIDATION_BUDGET_MS plus at most one probe overrun.
        slow = rule({"subject_regex": "(a|b|ab)*c"})
        started = time.perf_counter()
        errors = rules.validate_rules([slow] * 10)
        elapsed_ms = (time.perf_counter() - started) * 1000
        self.assertTrue(errors)
        self.assertLess(elapsed_ms, rules.VALIDATION_BUDGET_MS + rules.GUARD_SECONDS * 1000)

    def test_an_unknown_then_is_rejected(self):
        errors = rules.validate_rules([rule({"from": "a@b"}, "maybe")])
        self.assertEqual([(e.index) for e in errors], [0])
        self.assertIn("then", errors[0].message)

    def test_an_unknown_top_level_key_is_rejected(self):
        errors = rules.validate_rules([{"match": {"from": "a@b"}, "then": "important", "extra": 1}])
        self.assertEqual([e.index for e in errors], [0])
        self.assertIn("extra", errors[0].message)

    def test_an_unknown_match_key_is_rejected(self):
        errors = rules.validate_rules([rule({"from": "a@b", "bogus": "x"})])
        self.assertEqual([e.index for e in errors], [0])
        self.assertIn("bogus", errors[0].message)

    def test_a_rule_needs_exactly_one_matcher(self):
        self.assertEqual(len(rules.validate_rules([rule({})])), 1)
        both = rule({"from": "a@b", "subject_regex": "x"})
        self.assertEqual(len(rules.validate_rules([both])), 1)

    def test_from_domain_is_refused(self):
        errors = rules.validate_rules([rule({"from_domain": "bank.dk"})])
        self.assertEqual([e.index for e in errors], [0])

    def test_more_than_50_rules_is_refused(self):
        checked = [rule({"from": f"a{i}@b"}, "important") for i in range(rules.MAX_RULES + 1)]
        errors = rules.validate_rules(checked)
        self.assertEqual(len(errors), 1)
        self.assertIn("50", errors[0].message)

    def test_exactly_50_rules_is_allowed(self):
        checked = [rule({"from": f"a{i}@b"}, "important") for i in range(rules.MAX_RULES)]
        self.assertEqual(rules.validate_rules(checked), [])

    def test_not_a_list_is_refused(self):
        self.assertEqual(len(rules.validate_rules("not a list")), 1)

    def test_empty_rules_are_fine(self):
        self.assertEqual(rules.validate_rules([]), [])
        self.assertEqual(rules.validate_rules(None), [])


class ReasonTests(unittest.TestCase):
    def test_the_canned_reason_names_the_glob(self):
        profile = Rule.model_validate(rule({"from": "*@bank.dk"}, "important"))
        self.assertEqual(rules.match_reason(profile), "Matched your rule: from *@bank.dk")


class MalformedEvaluationTests(unittest.TestCase):
    def test_a_rule_with_no_regex_does_not_match_a_subject(self):
        entry = rules.Compilable(Rule.model_validate(rule({"from": "a@b"}, "important")))
        self.assertIsNone(rules.evaluate([entry], mail("b@c", "anything")))

    def test_a_broken_compiled_regex_object_is_no_match(self):
        class Boom:
            pattern = "x"

            def search(self, _subject: str):
                raise re.error("boom")

        entry = rules.Compilable(
            Rule.model_validate(rule({"subject_regex": "x"}, "important")),
            regex=Boom(),  # type: ignore[arg-type]
        )
        self.assertIsNone(rules.evaluate([entry], mail("a@b", "x")))
