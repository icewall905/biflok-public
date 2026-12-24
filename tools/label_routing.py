#!/usr/bin/env python3
"""Prepare a blind household route review and freeze its labelled subsets."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from replay_routing import ROOT, route_labels

PRIVATE = (ROOT / "eval/local").resolve()
REVIEW_CONTEXT = {
    "text", "voice", "persona", "area", "previous_reply", "previous_turn_age_seconds",
}


def private_path(value: str) -> Path:
    path = Path(value).resolve()
    if not path.is_relative_to(PRIVATE):
        raise argparse.ArgumentTypeError("Household files must stay under eval/local")
    return path


def write_private(path: Path, payload: dict | list) -> None:
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(data)


def prepare(cases: list, source_hash: str, output: Path) -> None:
    review = [
        {
            "id": f"case-{index:03d}",
            "context": {key: value for key, value in row["input"].items() if key in REVIEW_CONTEXT},
            "partition": None,
            "expected": None,
            "exclusion_reason": None,
        }
        for index, row in enumerate(cases, 1)
    ]
    write_private(output, {"source_sha256": source_hash, "review_status": "draft", "cases": review})
    print(f"Prepared {len(review)} cases for blind review.")


def freeze(cases: list, source_hash: str, review: dict, partition: str, output: Path) -> None:
    results = review.get("cases")
    if review.get("source_sha256") != source_hash or not isinstance(results, list) or len(results) != len(cases):
        raise ValueError("The review does not match the captured sample")
    if review.get("review_status") != "reviewed":
        raise ValueError("The routing labels are still a draft")
    subsets = {"tuning": [], "held-out": []}
    excluded = 0
    for index, (case, item) in enumerate(zip(cases, results, strict=True), 1):
        case_id = f"case-{index:03d}"
        if item.get("id") != case_id:
            raise ValueError(f"Case {index} is missing or out of order")
        assignment = item.get("partition")
        if assignment == "excluded" and item.get("exclusion_reason") and item.get("expected") is None:
            excluded += 1
            continue
        if assignment not in subsets:
            raise ValueError(f"Case {index} needs a partition or an exclusion reason")
        expected = route_labels(item, "expected", index)
        mycroft = route_labels(case, "mycroft", index)
        if expected.keys() != mycroft.keys():
            raise ValueError(f"Case {index} needs the same observed and expected label fields")
        subsets[assignment].append({**case, "id": case_id, "expected": expected})
    for name, rows in subsets.items():
        silence = {row["expected"]["expert"] is None and row["expected"].get("operation") is None for row in rows}
        if len(silence) != 2:
            raise ValueError(f"The {name} subset needs both silence and actionable labels")
    write_private(output, subsets[partition])
    print(f"Froze {len(subsets[partition])} {partition} cases; {excluded} excluded from the sample.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=private_path)
    commands = parser.add_subparsers(dest="command", required=True)
    blind = commands.add_parser("prepare")
    blind.add_argument("output", type=private_path)
    labelled = commands.add_parser("freeze")
    labelled.add_argument("review", type=private_path)
    labelled.add_argument("partition", choices=("tuning", "held-out"))
    labelled.add_argument("output", type=private_path)
    args = parser.parse_args()
    try:
        sample = args.sample.read_bytes()
        source_hash = hashlib.sha256(sample).hexdigest()
        cases = json.loads(sample)
        if not isinstance(cases, list) or not cases:
            raise ValueError("The captured sample is empty or invalid")
        if args.command == "prepare":
            prepare(cases, source_hash, args.output)
        else:
            review = json.loads(args.review.read_bytes())
            freeze(cases, source_hash, review, args.partition, args.output)
    except FileExistsError:
        parser.exit(2, "The output file already exists. Choose a new private path.\n")
    except ValueError as error:
        message = error.args[0]
        if isinstance(error, json.JSONDecodeError):
            message = "Invalid review JSON."
        parser.exit(2, f"{message}\n")
    except (OSError, AttributeError, KeyError, TypeError):
        parser.exit(2, "Invalid or inaccessible routing review data. Check the sample, partitions and label fields.\n")


if __name__ == "__main__":
    main()
