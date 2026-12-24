#!/usr/bin/env python3
"""Replay labelled routing cases without contacting a live assistant."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
from statistics import median, quantiles
import sys
from time import perf_counter
from typing import TYPE_CHECKING

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from biflok.env_aliases import resolve_environment
from biflok.routing.catalog import Catalog, RoutingConfig
from biflok.routing.engine import ModelRoute, RouteResult, Router, RoutingInput

if TYPE_CHECKING:
    from biflok.config import Backend

PARITY_FIELDS = {"expert", "capabilities", "operation", "room", "target"}
MYCROFT_PATHS = {"fast", "silent", "specialist"}
# The classifier verdict the noise report replays with: it ignores everything, as the
# household cases expect, so the report runs in CI without a model.
STUB_ROUTE = ModelRoute(expert="generalist", capabilities=["general"], confidence=.9, ignore=True)


def stub_classifier():
    """A stand-in classifier that answers every ambiguous turn with the same verdict."""
    async def classify(*_):
        return STUB_ROUTE

    return classify


def flatten(result: RouteResult) -> dict:
    actual = result.model_dump()
    actual["operation"] = result.candidate.operation if result.candidate else None
    actual["parameters"] = result.candidate.parameters if result.candidate else None
    actual["target"] = result.candidate.target if result.candidate else None
    return actual


def mismatch(expected: dict, actual: dict, *, exact: bool) -> dict:
    differences = {}
    for key, value in expected.items():
        got = actual.get(key)
        if key == "capabilities":
            matches = set(value) == set(got) if exact else set(value).issubset(got)
        else:
            matches = key in actual and value == got
        if not matches:
            differences[key] = {"expected": value, "actual": got}
    return differences


def route_labels(row: dict, side: str, index: int) -> dict:
    labels = row.get(side)
    if not isinstance(labels, dict) or not {"expert", "capabilities"} <= labels.keys() <= PARITY_FIELDS:
        raise ValueError(f"Case {index} has missing or unknown {side} label fields")
    capabilities = labels["capabilities"]
    if not isinstance(capabilities, list) or not all(isinstance(cap, str) for cap in capabilities):
        raise ValueError(f"Case {index} has invalid capability labels")
    if any(value is not None and not isinstance(value, str) for key, value in labels.items() if key != "capabilities"):
        raise ValueError(f"Case {index} has an invalid route label")
    return labels


def cohort_of(expected: dict) -> str:
    """Whether the labels say this utterance is noise, or a request to answer."""
    return "silence" if expected.get("lane") == "silent" else "actionable"


def breakdown(counts: Counter) -> str:
    """A count with the reasons behind it, as `6 (classifier_ignore 6)`."""
    if not counts:
        return "0"
    return f"{sum(counts.values())} (" + ", ".join(f"{reason} {count}" for reason, count in sorted(counts.items())) + ")"


def latency(samples: list[float]) -> tuple[float, float]:
    return median(samples), quantiles(samples, n=20, method="inclusive")[-1] if len(samples) > 1 else samples[0]


def noise_report_lines(*, cases: int, cohorts: Counter, false_replies: Counter, missed_replies: Counter,
                       silence_timings: dict[str, list[float]]) -> list[str]:
    """The noise report: what answered noise, what it missed, and how fast silence was."""
    lines = [f"Noise report: {cases} cases, {cohorts['silence']} that should stay silent, "
             f"{cohorts['actionable']} that should be answered.",
             f"False replies: {breakdown(false_replies)}.",
             f"Missed replies: {breakdown(missed_replies)}.",
             "Silence latency by reason:"]
    for reason, samples in sorted(silence_timings.items()):
        middle, slow = latency(samples)
        lines.append(f"  {reason}: {len(samples)} silent, median {middle:.2f} ms, p95 {slow:.2f} ms")
    if not silence_timings:
        lines.append("  no turn was silenced.")
    return lines


async def replay(args, *, model: tuple[httpx.AsyncClient, Backend] | None = None) -> int:
    household = args.compare_mycroft or args.recorded_mycroft
    if household and not args.corpus.resolve().is_relative_to((ROOT / "eval/local").resolve()):
        raise ValueError("Household parity comparison expects a corpus under eval/local")
    semantic = None
    if args.embed_cache:
        from biflok.routing.semantic import NearestNeighbors
        semantic = NearestNeighbors(args.embed_cache, local_only=not args.download_model)
    catalog = Catalog(args.seed)
    if args.base_config is not None:
        catalog = catalog.with_config(RoutingConfig.model_validate_json(args.base_config.read_bytes()))
        if semantic is not None:
            semantic = semantic.for_config(catalog.config)
    classifier = stub_classifier() if args.stub_classifier else None
    if model and classifier is None:
        from biflok.routing.classifier import build_classifier
        classifier = build_classifier(*model, config=catalog.config)
    router = Router(catalog, semantic, classifier)
    draft_router = None
    if args.draft_config is not None:
        config = RoutingConfig.model_validate_json(args.draft_config.read_bytes())
        draft_router = Router(
            catalog.with_config(config), semantic.for_config(config) if semantic is not None else None,
            build_classifier(*model, config=config) if model else None,
        )
    cases = json.loads(args.corpus.read_text())
    if not cases:
        raise ValueError("Replay corpus is empty")
    timings = []
    failures = baseline_failures = regressions = improvements = changed_cases = 0
    totals, expert_matches, exact_matches, baseline_matches = Counter(), Counter(), Counter(), Counter()
    classifier_outcomes = Counter()
    lane_timings: dict[str, list[float]] = {}
    differing_fields = Counter()
    false_replies = missed_replies = 0
    noise_cohorts, noise_false, noise_missed = Counter(), Counter(), Counter()
    silence_timings: dict[str, list[float]] = {}
    for index, row in enumerate(cases, 1):
        if not isinstance(row, dict):
            raise ValueError(f"Case {index} must be an object")
        principal = None
        if household:
            mycroft = route_labels(row, "mycroft", index)
            principal = row.get("verified_user_id")
            if principal is not None and (not isinstance(principal, str) or principal not in router.catalog.people):
                raise ValueError(f"Case {index} specifies a verified user missing from the seed")
            if args.compare_mycroft:
                expected = route_labels(row, "expected", index)
                if mycroft.keys() != expected.keys():
                    raise ValueError(f"Case {index} must have the same route fields on both sides")
            else:
                recorded_path = row.get("mycroft_path")
                if not isinstance(recorded_path, str) or recorded_path not in MYCROFT_PATHS:
                    raise ValueError(f"Case {index} needs a supported Mycroft path")
                expected = mycroft
        else:
            expected = {key: value for key, value in row.items() if key not in {"input", "id"}}
        try:
            turn = RoutingInput.model_validate(row["input"])
        except (ValueError, KeyError) as error:
            raise ValueError(f"Case {index} has an invalid routing input") from error
        started = perf_counter()
        result = await router.route(turn, trusted_user_id=principal)
        if result.classifier is not None:
            classifier_outcomes[result.classifier] += 1
        elapsed = (perf_counter() - started) * 1000
        timings.append(elapsed)
        lane_timings.setdefault(result.lane, []).append(elapsed)
        if args.noise_report:
            cohort = cohort_of(expected)
            noise_cohorts[cohort] += 1
            if cohort == "silence" and result.lane != "silent":
                noise_false[result.reason] += 1
            elif cohort == "actionable" and result.lane == "silent":
                noise_missed[result.reason] += 1
            if result.lane == "silent":
                silence_timings.setdefault(result.reason, []).append(elapsed)
            continue
        actual = flatten(result)
        diffs = mismatch(expected, actual, exact=household)
        if draft_router is not None:
            draft = flatten(await draft_router.route(turn))
            draft_diffs = mismatch(expected, draft, exact=False)
            changed = [key for key, value in actual.items() if value != draft[key]]
            if changed:
                print(json.dumps({"case": row["id"], "changed": changed}))
            changed_cases += bool(changed)
            baseline_failures += bool(diffs)
            failures += bool(draft_diffs)
            regressions += bool(draft_diffs) and not diffs
            improvements += bool(diffs) and not draft_diffs
            continue
        if args.recorded_mycroft:
            totals[recorded_path] += 1
            expert_matches[recorded_path] += "expert" not in diffs
            exact_matches[recorded_path] += not diffs
            continue
        if args.compare_mycroft:
            baseline_failed = bool(mismatch(expected, mycroft, exact=True))
            cohort = "silence" if expected["expert"] is None and expected.get("operation") is None else "actionable"
            false_replies += cohort == "silence" and result.lane != "silent"
            missed_replies += cohort == "actionable" and result.lane == "silent"
            differing_fields.update(diffs.keys())
            totals[cohort] += 1
            exact_matches[cohort] += not diffs
            baseline_matches[cohort] += not baseline_failed
            baseline_failures += baseline_failed
            regressions += bool(diffs) and not baseline_failed
            improvements += not diffs and baseline_failed
        if diffs:
            failures += 1
            print(json.dumps(
                {"case": index, "fields": sorted(diffs)} if args.compare_mycroft
                else {"case": row["id"], "mismatches": diffs}
            ))
    if args.noise_report:
        for line in noise_report_lines(cases=len(cases), cohorts=noise_cohorts, false_replies=noise_false,
                                       missed_replies=noise_missed, silence_timings=silence_timings):
            print(line)
        # A reply to noise is the failure the household hears; the stub classifier misses
        # replies on purpose, so that count is reported without failing the run.
        return int(bool(sum(noise_false.values())))
    if draft_router is not None:
        print(f"Base {len(cases) - baseline_failures}/{len(cases)}, draft {len(cases) - failures}/{len(cases)}.")
        print(f"{changed_cases} changed routes, {regressions} regressions, {improvements} improvements.")
        return int(bool(regressions))
    p95 = quantiles(timings, n=20, method="inclusive")[-1] if len(timings) > 1 else timings[0]
    if args.recorded_mycroft:
        for path, total in sorted(totals.items()):
            print(f"{path}: expert or silence {expert_matches[path]}/{total}; all recorded fields {exact_matches[path]}/{total}.")
        print(f"Recorded-route agreement. Median {median(timings):.2f} ms, p95 {p95:.2f} ms.")
        return 0
    if args.compare_mycroft:
        print(f"Biflok {len(cases) - failures}/{len(cases)}, Mycroft {len(cases) - baseline_failures}/{len(cases)}.")
        print(f"{regressions} regressions, {improvements} improvements. Median {median(timings):.2f} ms, p95 {p95:.2f} ms.")
        print(f"False replies: {false_replies}; missed replies: {missed_replies}.")
        if differing_fields:
            print("Differing fields: " + ", ".join(f"{key} {count}" for key, count in sorted(differing_fields.items())) + ".")
        for lane, samples in sorted(lane_timings.items()):
            lane_p95 = quantiles(samples, n=20, method="inclusive")[-1] if len(samples) > 1 else samples[0]
            print(f"{lane}: {len(samples)} cases, median {median(samples):.2f} ms, p95 {lane_p95:.2f} ms.")
        parity_failed = False
        for cohort in ("silence", "actionable"):
            total = totals[cohort]
            if not total:
                print(f"{cohort}: no labelled cases.")
                parity_failed = True
                continue
            biflok, mycroft = exact_matches[cohort], baseline_matches[cohort]
            print(f"{cohort}: Biflok {biflok}/{total}, Mycroft {mycroft}/{total}.")
            parity_failed |= biflok < mycroft
        if model:
            if classifier_outcomes:
                print("Classifier outcomes: " + ", ".join(
                    f"{status} {count}" for status, count in sorted(classifier_outcomes.items())
                ) + ".")
            else:
                print("The configured classifier was not reached by this corpus.")
            parity_failed |= not classifier_outcomes or bool(
                classifier_outcomes["unavailable"] or classifier_outcomes["timeout"]
            )
        return int(parity_failed)
    print(f"{len(cases) - failures}/{len(cases)} passed. Median {median(timings):.2f} ms, p95 {p95:.2f} ms.")
    return int(bool(failures))


async def run_cli(args) -> int:
    if args.stub_classifier or not args.configured_classifier:
        return await replay(args)
    from biflok.config import Backend

    environment = resolve_environment(os.environ)
    try:
        backend = Backend(
            url=environment["BIFLOK_PRIMARY_URL"], model=environment["BIFLOK_PRIMARY_MODEL"],
            api_key=environment.get("BIFLOK_PRIMARY_API_KEY") or None,
            disable_thinking=environment.get("BIFLOK_PRIMARY_DISABLE_THINKING", "false"),
        )
    except (KeyError, ValueError):
        raise ValueError("Set valid BIFLOK_PRIMARY_URL and BIFLOK_PRIMARY_MODEL classifier settings.") from None
    async with httpx.AsyncClient(trust_env=False) as client:
        return await replay(args, model=(client, backend))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=ROOT / "eval/routing_cases.json")
    parser.add_argument("--seed", type=Path)
    parser.add_argument("--embed-cache", type=Path)
    parser.add_argument("--download-model", action="store_true")
    parser.add_argument("--base-config", type=Path, help="routing definition JSON for the replay base")
    parser.add_argument("--configured-classifier", action="store_true",
                        help="send ambiguous utterances to the classifier configured by BIFLOK_PRIMARY_*")
    parser.add_argument("--stub-classifier", action="store_true",
                        help="answer ambiguous turns with a fixed ignore verdict, so no model is called")
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--draft-config", type=Path, help="routing definition JSON to compare against the replay base")
    comparison.add_argument("--compare-mycroft", action="store_true", help="compare exact route labels in a private corpus")
    comparison.add_argument("--recorded-mycroft", action="store_true", help="report agreement with recorded Mycroft routes")
    comparison.add_argument("--noise-report", action="store_true",
                            help="print false replies, missed replies and silence latency by reason")
    return parser


if __name__ == "__main__":
    parser = build_parser()
    args = parser.parse_args()
    if (args.compare_mycroft or args.recorded_mycroft) and args.download_model:
        parser.error("Cache the embedding model with synthetic cases before household comparison")
    try:
        sys.exit(asyncio.run(run_cli(args)))
    except (OSError, ValueError) as error:
        parser.exit(2, f"Replay failed: {error}\n")
