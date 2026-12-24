#!/usr/bin/env python3
"""Run the offline routing and policy suites and compare them with a baseline.

The runner drives the existing replay scripts in tools/, so every score keeps one
source of truth. It stays offline: no model, network, database or private corpus is
touched, the only private path opened is the routing seed, and each suite is bounded
by a timeout. Reports carry totals, pass counts, latency and failing case ids, never
household text. The routing script reports per-case median and p95; the policy script
reports no per-case timing, so that suite carries its wall time.

Exit codes: 0 no regression, 1 regression against the baseline, 2 the run failed.
"""

import argparse
import asyncio
from contextlib import redirect_stdout
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import functools
import importlib.util
import io
import json
from pathlib import Path
import re
import sys
from time import perf_counter
from types import ModuleType, SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ROUTING_CORPUS = ROOT / "eval" / "routing_cases.json"
POLICY_CORPUS = ROOT / "eval" / "tool_cases.json"
PRIVATE_SEED = ROOT / "eval" / "local" / "mycroft-routing-seed.json"
DEFAULT_BASELINE = ROOT / "eval" / "baseline.json"
REPORT_VERSION = 1
BASELINE_VERSION = 1
BASELINE_NOTE = "Generated from synthetic routing and policy fixtures; the baseline holds no household text."
BASELINE_FIELDS = ("total", "passed", "writes")
SUITE_TIMEOUT_SECONDS = 120.0
OPTIONAL_SUITES = frozenset({"routing_seed"})
SUITE_LABELS = {"routing": "routing (built-in)", "routing_seed": "routing (private seed)", "policy": "policy"}
ROUTING_SUMMARY = re.compile(
    r"^(?P<passed>\d+)/(?P<total>\d+) passed\. Median (?P<median>\d+(?:\.\d+)?) ms, p95 (?P<p95>\d+(?:\.\d+)?) ms\.$"
)
POLICY_SUMMARY = re.compile(r"^(?P<passed>\d+)/(?P<total>\d+) policy replay cases passed\.$")
POLICY_TOTALS = re.compile(
    r"^(?P<matches>\d+)/(?P<total>\d+) tool and target matches\. (?P<writes>\d+) writes on the noise/phantom set\.$"
)
POLICY_FAILURE = re.compile(r"^(?P<id>[^:]+): tool=.*$")


@dataclass(frozen=True)
class Suite:
    """Measured results for one replay suite."""

    total: int
    passed: int
    failed_ids: tuple[str, ...] = ()
    duration_ms: float = 0.0
    median_ms: float | None = None
    p95_ms: float | None = None
    writes: int | None = None
    matches: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serialize the suite, leaving out values it does not report."""
        data: dict[str, Any] = {
            "total": self.total,
            "passed": self.passed,
            "failed": self.total - self.passed,
            "failed_cases": list(self.failed_ids),
            "duration_ms": round(self.duration_ms, 2),
        }
        for key, value in (("median_ms", self.median_ms), ("p95_ms", self.p95_ms),
                           ("writes", self.writes), ("matches", self.matches)):
            if value is not None:
                data[key] = round(value, 2)
        return data


@dataclass(frozen=True)
class Comparison:
    """Difference between one run and a stored baseline."""

    baseline: str
    regressions: tuple[str, ...] = ()
    improvements: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """A run passes the gate when no suite regressed."""
        return not self.regressions

    def as_dict(self) -> dict[str, Any]:
        return {
            "baseline": self.baseline,
            "regressions": list(self.regressions),
            "improvements": list(self.improvements),
            "skipped": list(self.skipped),
        }


@dataclass(frozen=True)
class Report:
    """One offline run across every suite."""

    generated_at: str
    duration_ms: float
    suites: dict[str, Suite]
    comparison: Comparison | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serialize the run for --json and --output."""
        data: dict[str, Any] = {
            "version": REPORT_VERSION,
            "generated_at": self.generated_at,
            "duration_ms": round(self.duration_ms, 2),
            "suites": {name: suite.as_dict() for name, suite in self.suites.items()},
        }
        if self.comparison is not None:
            data["comparison"] = self.comparison.as_dict()
        return data


@dataclass(frozen=True)
class Baseline:
    """Stored pass counts and the zero-writes invariant."""

    version: int
    note: str
    generated_at: str
    suites: dict[str, dict[str, Any]]

    @classmethod
    def from_dict(cls, data: Any) -> "Baseline":
        """Validate a stored baseline document."""
        if not isinstance(data, dict) or data.get("version") != BASELINE_VERSION:
            raise ValueError("Unsupported eval baseline")
        suites = data.get("suites")
        if not isinstance(suites, dict) or not suites:
            raise ValueError("Eval baseline has no suites")
        for name, entry in suites.items():
            if not isinstance(entry, dict):
                raise ValueError(f"Eval baseline suite {name} is invalid")
            if not all(isinstance(entry.get(key), int) for key in ("total", "passed")):
                raise ValueError(f"Eval baseline suite {name} is missing pass counts")
            if entry.get("writes") is not None and not isinstance(entry["writes"], int):
                raise ValueError(f"Eval baseline suite {name} has an invalid write count")
        return cls(
            version=BASELINE_VERSION,
            note=str(data.get("note", "")),
            generated_at=str(data.get("generated_at", "")),
            suites={name: dict(entry) for name, entry in suites.items()},
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "note": self.note,
            "generated_at": self.generated_at,
            "suites": {name: dict(entry) for name, entry in self.suites.items()},
        }


def baseline_from_report(report: Report, *, note: str = BASELINE_NOTE) -> Baseline:
    """Reduce a run to the pass counts and write counts a baseline keeps."""
    return Baseline(
        version=BASELINE_VERSION,
        note=note,
        generated_at=report.generated_at,
        suites={
            name: {key: value for key, value in suite.as_dict().items() if key in BASELINE_FIELDS}
            for name, suite in report.suites.items()
        },
    )


def compare(report: Report, baseline: Baseline, *, label: str) -> Comparison:
    """List every suite whose passes dropped or whose writes rose."""
    regressions: list[str] = []
    improvements: list[str] = []
    skipped: list[str] = []
    for name, expected in baseline.suites.items():
        actual = report.suites.get(name)
        if actual is None:
            if name in OPTIONAL_SUITES:
                skipped.append(f"{name} (optional suite absent)")
            else:
                regressions.append(f"{name}: suite missing from this run")
            continue
        if actual.passed < expected["passed"]:
            regressions.append(f"{name}: passes dropped from {expected['passed']} to {actual.passed}")
        elif actual.passed > expected["passed"]:
            improvements.append(f"{name}: passes rose from {expected['passed']} to {actual.passed}")
        writes = expected.get("writes")
        if writes is not None:
            if actual.writes is None:
                regressions.append(f"{name}: writes are no longer reported, baseline {writes}")
            elif actual.writes > writes:
                regressions.append(f"{name}: writes rose from {writes} to {actual.writes}")
    for name, suite in report.suites.items():
        if name not in baseline.suites:
            improvements.append(f"{name}: new suite ({suite.passed}/{suite.total} passed)")
    return Comparison(
        baseline=label,
        regressions=tuple(regressions),
        improvements=tuple(improvements),
        skipped=tuple(skipped),
    )


@functools.lru_cache(maxsize=None)
def load_replay(name: str) -> ModuleType:
    """Import a replay script by path, because tools/ is not a package."""
    path = ROOT / "tools" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"biflok_eval_{name}", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Could not load {path.name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def failure_case_id(line: str) -> str:
    """Keep the case id of a routing failure and drop its expected and actual values."""
    try:
        payload = json.loads(line)
    except ValueError:
        raise ValueError("Unexpected routing replay output") from None
    case = payload.get("case") if isinstance(payload, dict) else None
    if not isinstance(case, (str, int)):
        raise ValueError("Unexpected routing replay output")
    return str(case)


def parse_routing(output: str, duration_ms: float) -> Suite:
    """Read the routing summary, median and p95, and the failing case ids."""
    passed = total = 0
    median_ms = p95_ms = None
    failed: list[str] = []
    for line in output.splitlines():
        summary = ROUTING_SUMMARY.match(line)
        if summary:
            passed, total = int(summary["passed"]), int(summary["total"])
            median_ms, p95_ms = float(summary["median"]), float(summary["p95"])
        elif line.startswith("{"):
            failed.append(failure_case_id(line))
        elif line:
            raise ValueError("Unexpected routing replay output")
    if not total:
        raise ValueError("Routing replay printed no summary")
    if total != passed + len(failed):
        raise ValueError("Routing replay summary disagrees with its failing cases")
    return Suite(total=total, passed=passed, failed_ids=tuple(failed), duration_ms=duration_ms,
                 median_ms=median_ms, p95_ms=p95_ms)


def parse_policy(output: str, duration_ms: float) -> Suite:
    """Read the policy summary, the tool and target match count, and the write count."""
    passed = total = matches = writes = None
    failed: list[str] = []
    for line in output.splitlines():
        summary = POLICY_SUMMARY.match(line)
        totals = POLICY_TOTALS.match(line)
        failure = POLICY_FAILURE.match(line)
        if summary:
            passed, total = int(summary["passed"]), int(summary["total"])
        elif totals:
            matches, writes = int(totals["matches"]), int(totals["writes"])
        elif failure:
            failed.append(failure["id"])
        elif line:
            raise ValueError("Unexpected policy replay output")
    if total is None or matches is None or writes is None:
        raise ValueError("Policy replay printed no summary")
    if total != passed + len(failed):
        raise ValueError("Policy replay summary disagrees with its failing cases")
    return Suite(total=total, passed=passed, failed_ids=tuple(failed), duration_ms=duration_ms,
                 matches=matches, writes=writes)


async def run_routing(corpus: Path, seed: Path | None) -> Suite:
    """Replay the routing corpus with the built-in catalog or the private overlay.

    The noise cases need a classifier verdict, and this runner stays offline, so the replay
    answers them with the stub the parity replay used: a fixed "not for me".
    """
    module = load_replay("replay_routing")
    options = SimpleNamespace(corpus=corpus, seed=seed, embed_cache=None, download_model=False,
                              compare_mycroft=False, recorded_mycroft=False, base_config=None, draft_config=None,
                              stub_classifier=True, noise_report=False)
    buffer = io.StringIO()
    started = perf_counter()
    with redirect_stdout(buffer):
        status = await asyncio.wait_for(module.replay(options), SUITE_TIMEOUT_SECONDS)
    if status not in (0, 1):
        raise ValueError("Routing replay returned an unexpected status")
    return parse_routing(buffer.getvalue(), (perf_counter() - started) * 1000)


async def run_policy(corpus: Path) -> Suite:
    """Replay the policy corpus against the simulated providers."""
    module = load_replay("replay_tools")
    buffer = io.StringIO()
    started = perf_counter()
    with redirect_stdout(buffer):
        status = await asyncio.wait_for(module.run(corpus), SUITE_TIMEOUT_SECONDS)
    if status not in (0, 1):
        raise ValueError("Policy replay returned an unexpected status")
    return parse_policy(buffer.getvalue(), (perf_counter() - started) * 1000)


async def run_suites(*, routing: Path, policy: Path, seed: Path | None) -> dict[str, Suite]:
    """Run the built-in catalog, then the private overlay when present, then policy."""
    suites = {"routing": await run_routing(routing, None)}
    if seed is not None:
        suites["routing_seed"] = await run_routing(routing, seed)
    suites["policy"] = await run_policy(policy)
    return suites


def build_report(suites: dict[str, Suite], *, generated_at: str, duration_ms: float) -> Report:
    """Assemble one report document from the measured suites."""
    return Report(generated_at=generated_at, duration_ms=duration_ms, suites=dict(suites))


def describe(name: str, suite: Suite) -> str:
    """Summarize one suite without any utterance text."""
    parts = [f"{SUITE_LABELS.get(name, name)}: {suite.passed}/{suite.total} cases passed"]
    if suite.matches is not None:
        parts.append(f"{suite.matches}/{suite.total} tool and target matches")
    if suite.writes is not None:
        parts.append(f"{suite.writes} writes")
    if suite.median_ms is not None and suite.p95_ms is not None:
        parts.append(f"median {suite.median_ms:.2f} ms, p95 {suite.p95_ms:.2f} ms")
    else:
        parts.append(f"{suite.duration_ms:.2f} ms")
    return ", ".join(parts) + "."


def render(report: Report) -> str:
    """Render the run as text, naming failing case ids only."""
    lines: list[str] = []
    for name, suite in report.suites.items():
        lines.append(describe(name, suite))
        if suite.failed_ids:
            lines.append(f"  failing cases: {', '.join(suite.failed_ids)}")
    return "\n".join(lines)


def render_comparison(comparison: Comparison) -> str:
    """Render the baseline verdict with one line per change."""
    count = len(comparison.regressions)
    verdict = "no regressions" if comparison.ok else f"{count} regression{'s' if count != 1 else ''}"
    lines = [f"Baseline {comparison.baseline}: {verdict}."]
    lines.extend(f"  regression: {item}" for item in comparison.regressions)
    lines.extend(f"  improvement: {item}" for item in comparison.improvements)
    lines.extend(f"  skipped: {item}" for item in comparison.skipped)
    return "\n".join(lines)


def display_path(path: Path) -> str:
    """Show a path relative to the repository when it lives inside it."""
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def evaluate(args: argparse.Namespace) -> int:
    """Run every suite, compare with the baseline, and write the requested output."""
    seed = PRIVATE_SEED if PRIVATE_SEED.is_file() else None
    started = perf_counter()
    suites = asyncio.run(run_suites(routing=ROUTING_CORPUS, policy=POLICY_CORPUS, seed=seed))
    report = build_report(suites, generated_at=timestamp(), duration_ms=(perf_counter() - started) * 1000)

    comparison = None
    if args.update_baseline:
        args.baseline.write_text(json.dumps(baseline_from_report(report).as_dict(), indent=2) + "\n")
    elif args.baseline.is_file():
        baseline = Baseline.from_dict(json.loads(args.baseline.read_text()))
        comparison = compare(report, baseline, label=display_path(args.baseline))
        report = replace(report, comparison=comparison)

    if args.output is not None:
        args.output.write_text(json.dumps(report.as_dict(), indent=2) + "\n")
    if args.json:
        if comparison is None:
            if not args.update_baseline:
                print(f"No baseline at {display_path(args.baseline)}.", file=sys.stderr)
        elif not comparison.ok:
            print(render_comparison(comparison), file=sys.stderr)
        print(json.dumps(report.as_dict(), indent=2))
    else:
        print(render(report))
        if comparison is not None:
            print(render_comparison(comparison))
        elif args.update_baseline:
            print(f"Wrote baseline {display_path(args.baseline)}.")
        else:
            print(f"No baseline at {display_path(args.baseline)}. Record one with --update-baseline.")
    return 0 if comparison is None or comparison.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write the JSON report to this path")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE, help="baseline to compare or rewrite")
    parser.add_argument("--update-baseline", action="store_true", help="rewrite the baseline from this run")
    parser.add_argument("--json", action="store_true", help="print the report as JSON on stdout")
    args = parser.parse_args(argv)
    try:
        return evaluate(args)
    except (OSError, TimeoutError, ValueError) as error:
        print(f"Eval failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
