"""The offline noise report: what answered noise, what it missed, and how fast silence was."""

import asyncio
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


def load_runner():
    """Load tools/replay_routing.py by path, because tools/ is not a package."""
    spec = importlib.util.spec_from_file_location("biflok_replay_routing", ROOT / "tools/replay_routing.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = load_runner()
CORPUS = ROOT / "eval/routing_cases.json"


def report(corpus: Path) -> tuple[list[str], int]:
    """Run the noise report the way CI does: no model, and a stub classifier."""
    args = runner.build_parser().parse_args(["--corpus", str(corpus), "--noise-report", "--stub-classifier"])
    output = io.StringIO()
    with redirect_stdout(output):
        status = asyncio.run(runner.run_cli(args))
    return output.getvalue().strip().splitlines(), status


def write_corpus(directory: str, cases: list) -> Path:
    path = Path(directory) / "cases.json"
    path.write_text(json.dumps(cases))
    return path


class HouseholdCorpusTests(unittest.TestCase):
    def test_the_report_runs_with_a_stub_classifier_and_no_model(self):
        cases = json.loads(CORPUS.read_text())
        silent = sum(1 for case in cases if case.get("lane") == "silent")
        lines, status = report(CORPUS)
        self.assertEqual(status, 0)
        self.assertEqual(lines[0], f"Noise report: {len(cases)} cases, {silent} that should stay silent, "
                                    f"{len(cases) - silent} that should be answered.")
        self.assertEqual(lines[1], "False replies: 0.")
        self.assertRegex(lines[2], r"^Missed replies: \d+")
        self.assertEqual(lines[3], "Silence latency by reason:")
        reasons = [line for line in lines[4:] if line.startswith("  ")]
        self.assertTrue(reasons)
        for line in reasons:
            self.assertRegex(line, r"^  [a-z0-9_]+: \d+ silent, median \d+\.\d\d ms, p95 \d+\.\d\d ms$")

    def test_the_report_names_the_reason_that_missed_a_request(self):
        lines, _ = report(CORPUS)
        missed = next(line for line in lines if line.startswith("Missed replies:"))
        self.assertIn("classifier_ignore", missed)


class FalseReplyTests(unittest.TestCase):
    def test_a_reply_to_noise_fails_the_report_and_is_named_by_reason(self):
        with tempfile.TemporaryDirectory() as directory:
            corpus = write_corpus(directory, [
                {"id": "answered-noise", "input": {"text": "Turn on the kitchen lamps", "voice": False},
                 "lane": "silent"},
                {"id": "silenced-noise", "input": {"text": "What? What the fuck?"}, "lane": "silent"},
                {"id": "request", "input": {"text": "What's the weather tomorrow?"},
                 "expert": "research", "capabilities": ["weather"]},
            ])
            lines, status = report(corpus)
        self.assertEqual(status, 1)
        self.assertEqual(lines[0], "Noise report: 3 cases, 2 that should stay silent, 1 that should be answered.")
        self.assertRegex(lines[1], r"^False replies: 1 \([a-z0-9_]+ 1\)\.$")
        self.assertEqual(lines[2], "Missed replies: 0.")
        self.assertIn("  reaction: 1 silent, median", "\n".join(lines))


class ReportLineTests(unittest.TestCase):
    def test_a_breakdown_names_every_reason_behind_the_count(self):
        counts = runner.Counter({"fallback": 2, "keyword": 1})
        self.assertEqual(runner.breakdown(counts), "3 (fallback 2, keyword 1)")
        self.assertEqual(runner.breakdown(runner.Counter()), "0")

    def test_the_latency_of_a_reason_is_reported_from_its_silences(self):
        self.assertEqual(runner.latency([2.5]), (2.5, 2.5))
        middle, slow = runner.latency([1.0, 2.0, 3.0, 4.0])
        self.assertEqual((middle, slow), (2.5, 3.85))

    def test_an_answered_label_is_a_request_and_a_silent_label_is_noise(self):
        self.assertEqual(runner.cohort_of({"lane": "silent"}), "silence")
        self.assertEqual(runner.cohort_of({"expert": "research"}), "actionable")


if __name__ == "__main__":
    unittest.main()
