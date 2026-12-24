"""Unit tests for the offline eval runner's report and baseline comparison."""

import asyncio
import importlib.util
import json
from pathlib import Path
import unittest

TOOLS = Path(__file__).resolve().parents[2] / "tools"


def load_runner():
    """Load tools/eval.py by path, because tools/ is not a package."""
    spec = importlib.util.spec_from_file_location("biflok_eval_runner", TOOLS / "eval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = load_runner()

# The three controls the stub classifier cannot route: it answers every ambiguous turn
# with a fixed "not for me", so an addressed turn that reaches it is silenced.
STUB_SILENCED = {"request-turn-146", "request-turn-359"}

BASELINE_SUITES = {
    "routing": {"total": 53, "passed": 53},
    "routing_seed": {"total": 53, "passed": 53},
    "policy": {"total": 38, "passed": 38, "writes": 0},
}


def make_suite(*, total=53, passed=53, failed_ids=(), median_ms=None, p95_ms=None, writes=None, matches=None):
    return runner.Suite(total=total, passed=passed, failed_ids=tuple(failed_ids), duration_ms=1.0,
                        median_ms=median_ms, p95_ms=p95_ms, writes=writes, matches=matches)


def make_report(suites, *, comparison=None):
    return runner.Report(generated_at="2026-12-07T18:00:00Z", duration_ms=20.0, suites=suites,
                         comparison=comparison)


def clean_suites():
    return {
        "routing": make_suite(median_ms=0.16, p95_ms=0.51),
        "routing_seed": make_suite(median_ms=0.31, p95_ms=0.48),
        "policy": make_suite(total=38, passed=38, matches=38, writes=0),
    }


def make_baseline(suites=None):
    entries = BASELINE_SUITES if suites is None else suites
    return runner.Baseline(version=runner.BASELINE_VERSION, note=runner.BASELINE_NOTE,
                           generated_at="2026-12-07T18:00:00Z",
                           suites={name: dict(entry) for name, entry in entries.items()})


class ComparisonTests(unittest.TestCase):
    def compare(self, suites, baseline=None):
        stored = make_baseline() if baseline is None else baseline
        return runner.compare(make_report(suites), stored, label="eval/baseline.json")

    def test_matching_baseline_passes(self):
        comparison = self.compare(clean_suites())
        self.assertTrue(comparison.ok)
        self.assertEqual(comparison.regressions, ())
        self.assertEqual(comparison.improvements, ())
        self.assertEqual(comparison.skipped, ())
        self.assertEqual(comparison.baseline, "eval/baseline.json")

    def test_dropped_routing_passes_is_a_regression(self):
        suites = clean_suites()
        suites["routing"] = make_suite(total=53, passed=52, failed_ids=("broadcast-case",),
                                       median_ms=0.2, p95_ms=0.6)
        comparison = self.compare(suites)
        self.assertFalse(comparison.ok)
        self.assertEqual(len(comparison.regressions), 1)
        self.assertIn("routing", comparison.regressions[0])
        self.assertIn("53", comparison.regressions[0])
        self.assertIn("52", comparison.regressions[0])

    def test_dropped_policy_passes_is_a_regression(self):
        suites = clean_suites()
        suites["policy"] = make_suite(total=38, passed=37, failed_ids=("read-light",), matches=36, writes=0)
        comparison = self.compare(suites)
        self.assertFalse(comparison.ok)
        self.assertEqual(comparison.regressions, ("policy: passes dropped from 38 to 37",))

    def test_zero_writes_invariant_is_a_regression(self):
        suites = clean_suites()
        suites["policy"] = make_suite(total=38, passed=38, matches=38, writes=1)
        comparison = self.compare(suites)
        self.assertFalse(comparison.ok)
        self.assertEqual(comparison.regressions, ("policy: writes rose from 0 to 1",))

    def test_unreported_writes_is_a_regression(self):
        suites = clean_suites()
        suites["policy"] = make_suite(total=38, passed=38, matches=38, writes=None)
        comparison = self.compare(suites)
        self.assertFalse(comparison.ok)
        self.assertEqual(comparison.regressions, ("policy: writes are no longer reported, baseline 0",))

    def test_missing_suite_is_a_regression(self):
        suites = clean_suites()
        del suites["policy"]
        comparison = self.compare(suites)
        self.assertFalse(comparison.ok)
        self.assertEqual(comparison.regressions, ("policy: suite missing from this run",))

    def test_absent_optional_suite_is_skipped(self):
        suites = clean_suites()
        del suites["routing_seed"]
        comparison = self.compare(suites)
        self.assertTrue(comparison.ok)
        self.assertEqual(comparison.regressions, ())
        self.assertEqual(comparison.skipped, ("routing_seed (optional suite absent)",))

    def test_improvement_is_not_a_regression(self):
        baseline = make_baseline({**BASELINE_SUITES, "routing": {"total": 53, "passed": 52}})
        comparison = self.compare(clean_suites(), baseline)
        self.assertTrue(comparison.ok)
        self.assertEqual(comparison.regressions, ())
        self.assertEqual(comparison.improvements, ("routing: passes rose from 52 to 53",))

    def test_new_suite_is_an_improvement(self):
        baseline = make_baseline({name: entry for name, entry in BASELINE_SUITES.items() if name != "policy"})
        comparison = self.compare(clean_suites(), baseline)
        self.assertTrue(comparison.ok)
        self.assertEqual(comparison.improvements, ("policy: new suite (38/38 passed)",))

    def test_baseline_round_trip(self):
        report = make_report(clean_suites())
        baseline = runner.baseline_from_report(report)
        stored = json.loads(json.dumps(baseline.as_dict()))
        loaded = runner.Baseline.from_dict(stored)
        self.assertEqual(loaded.as_dict(), baseline.as_dict())
        self.assertEqual(loaded.note, runner.BASELINE_NOTE)
        self.assertIn("synthetic", loaded.note)
        comparison = runner.compare(report, loaded, label="eval/baseline.json")
        self.assertTrue(comparison.ok)
        self.assertEqual(comparison.improvements, ())

    def test_baseline_rejects_an_unknown_version(self):
        with self.assertRaises(ValueError):
            runner.Baseline.from_dict({"version": runner.BASELINE_VERSION + 1, "suites": BASELINE_SUITES})

    def test_baseline_rejects_an_empty_document(self):
        with self.assertRaises(ValueError):
            runner.Baseline.from_dict({"version": runner.BASELINE_VERSION, "suites": {}})
        with self.assertRaises(ValueError):
            runner.Baseline.from_dict({"version": runner.BASELINE_VERSION, "suites": {"routing": {"total": 1}}})


class ReportTests(unittest.TestCase):
    def test_report_dict_lists_failing_case_ids(self):
        suites = {"routing": make_suite(total=53, passed=52, failed_ids=("broadcast-case",),
                                       median_ms=0.16, p95_ms=0.51)}
        data = make_report(suites).as_dict()
        self.assertEqual(data["version"], runner.REPORT_VERSION)
        self.assertEqual(data["suites"]["routing"]["failed"], 1)
        self.assertEqual(data["suites"]["routing"]["failed_cases"], ["broadcast-case"])
        self.assertEqual(data["suites"]["routing"]["median_ms"], 0.16)
        self.assertEqual(data["suites"]["routing"]["p95_ms"], 0.51)

    def test_report_dict_omits_unreported_latency(self):
        data = make_report(clean_suites()).as_dict()
        policy = data["suites"]["policy"]
        self.assertNotIn("median_ms", policy)
        self.assertNotIn("p95_ms", policy)
        self.assertEqual(policy["writes"], 0)
        self.assertEqual(policy["matches"], 38)

    def test_report_dict_carries_the_comparison(self):
        comparison = runner.Comparison(baseline="eval/baseline.json",
                                       regressions=("routing: passes dropped from 53 to 52",))
        data = make_report(clean_suites(), comparison=comparison).as_dict()
        self.assertEqual(data["comparison"]["regressions"], ["routing: passes dropped from 53 to 52"])
        self.assertEqual(data["comparison"]["improvements"], [])

    def test_baseline_reduces_a_report(self):
        data = runner.baseline_from_report(make_report(clean_suites())).as_dict()
        self.assertEqual(data["version"], runner.BASELINE_VERSION)
        self.assertEqual(data["suites"]["routing"], {"total": 53, "passed": 53})
        self.assertEqual(data["suites"]["policy"], {"total": 38, "passed": 38, "writes": 0})


class SuiteRunTests(unittest.TestCase):
    """The runner has to reach the replay scripts it drives, not only parse their output."""

    def test_the_routing_suite_runs_offline_and_reports_its_own_failures(self):
        suite = asyncio.run(runner.run_routing(runner.ROUTING_CORPUS, None))
        cases = json.loads(Path(runner.ROUTING_CORPUS).read_text())
        self.assertEqual(suite.total, len(cases))
        self.assertEqual(set(suite.failed_ids), STUB_SILENCED)
        self.assertEqual(suite.passed, len(cases) - len(STUB_SILENCED))
        self.assertIsNotNone(suite.median_ms)
        self.assertIsNotNone(suite.p95_ms)

    def test_the_repository_baseline_matches_the_suites_this_repository_runs(self):
        suites = asyncio.run(runner.run_suites(routing=runner.ROUTING_CORPUS,
                                               policy=runner.POLICY_CORPUS, seed=None))
        report = runner.build_report(suites, generated_at="2026-12-10T00:00:00Z", duration_ms=1.0)
        stored = runner.Baseline.from_dict(json.loads(runner.DEFAULT_BASELINE.read_text()))
        comparison = runner.compare(report, stored, label="eval/baseline.json")
        self.assertEqual(comparison.regressions, ())
        self.assertTrue(comparison.ok)
        policy_cases = json.loads(runner.POLICY_CORPUS.read_text())
        policy = report.suites["policy"]
        self.assertEqual(policy.total, len(policy_cases))
        self.assertEqual(policy.passed, len(policy_cases))
        self.assertEqual(policy.writes, 0)


class ParserTests(unittest.TestCase):
    def test_parse_routing_keeps_case_ids_only(self):
        output = "\n".join([
            '{"case": "broadcast-case", "mismatches": {"parameters": {"expected": {"text": "NASA is on TV."}}}}',
            "52/53 passed. Median 0.16 ms, p95 0.51 ms.",
        ])
        suite = runner.parse_routing(output, 12.0)
        self.assertEqual((suite.total, suite.passed), (53, 52))
        self.assertEqual(suite.failed_ids, ("broadcast-case",))
        self.assertEqual((suite.median_ms, suite.p95_ms), (0.16, 0.51))
        self.assertNotIn("NASA", json.dumps(suite.as_dict()))

    def test_parse_policy_reads_writes(self):
        output = "\n".join([
            "read-light: tool=ha.state, target=light.biflok_fixture, result={'writes': 1}",
            "37/38 policy replay cases passed.",
            "37/38 tool and target matches. 1 writes on the noise/phantom set.",
        ])
        suite = runner.parse_policy(output, 9.0)
        self.assertEqual((suite.total, suite.passed), (38, 37))
        self.assertEqual(suite.failed_ids, ("read-light",))
        self.assertEqual((suite.matches, suite.writes), (37, 1))

    def test_parse_rejects_unexpected_output(self):
        with self.assertRaises(ValueError):
            runner.parse_routing("Replay failed\n", 1.0)
        with self.assertRaises(ValueError):
            runner.parse_routing('{"case": "a"}\n53/53 passed. Median 0.16 ms, p95 0.51 ms.\n', 1.0)
        with self.assertRaises(ValueError):
            runner.parse_policy("", 1.0)
        with self.assertRaises(ValueError):
            runner.parse_policy("38/38 policy replay cases passed.\n", 1.0)
