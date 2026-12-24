#!/usr/bin/env python3
"""Errands offline eval: made-up errands on a made-up web through ``biflok.errands.plan``.

Each ``cases/*.json`` file holds a brief, the pages that exist, the result expected and the ``fake`` answers a
model could give. Some fakes are wrong on purpose, so the checks are tested too.

    uv run --project server python eval/errands/run.py                                 # fake, no network
    uv run --project server python eval/errands/run.py --real --endpoint URL --model NAME

``--real`` asks a real model, still on the made-up web, and compares only what was found. It fails when an
option that does not fit is said to fit; a missed option is printed. ``BIFLOK_EVAL_API_KEY`` is sent when set.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import date
import json
import os
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "server") not in sys.path:
    sys.path.insert(0, str(ROOT / "server"))

import httpx

from biflok.config import Backend
from biflok.errands import plan, trial

CASES = Path(__file__).resolve().parent / "cases"
TODAY = date(2026, 12, 23)
STREAMS = 3  # leaves room for the house on a shared model


def load(folder: Path = CASES) -> list[dict]:
    cases = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*.json"))]
    if not cases or len({case["id"] for case in cases}) != len(cases):
        raise SystemExit("no cases, or two with the same id")
    return cases


class MadeUpWeb:
    """Every search gives the case's results; only the case's pages exist."""

    def __init__(self, case: dict) -> None:
        self.case = case

    async def search(self, query: str) -> list[plan.Link]:
        if not self.case["results"]:
            raise LookupError("Search returned no usable results")
        return [plan.Link(**row) for row in self.case["results"]]

    async def open(self, url: str) -> plan.Page:
        page = self.case["pages"].get(url)
        if page is None:
            raise LookupError("That page could not be reached.")
        return plan.Page(url, page["title"], page["text"], tuple(plan.Link(**link) for link in page["links"]))


def scripted(case: dict) -> plan.Ask:
    answers = iter(case["fake"])

    async def ask(messages) -> str:
        # A script that is over keeps saying so, also when it is told to go on.
        return json.dumps(next(answers, {"findings": [], "next": {"do": "finish"}}))
    return ask


async def pursue(case: dict, ask: plan.Ask) -> plan.Errand:
    return await plan.pursue(ask, MadeUpWeb(case), plan.read_brief(case["brief"]), TODAY,
                             private_words=case.get("private_words", ()))


async def run(args: argparse.Namespace) -> int:
    bad = 0
    streams = asyncio.Semaphore(STREAMS)

    async def one(case: dict) -> tuple[dict, plan.Errand, float]:
        ask = trial.model(client, Backend(url=args.endpoint, model=args.model, disable_thinking=True,
                                          api_key=os.environ.get("BIFLOK_EVAL_API_KEY") or None)
                          ) if args.real else scripted(case)
        async with streams:
            start = monotonic()
            return case, await pursue(case, ask), monotonic() - start

    async with httpx.AsyncClient(trust_env=False, timeout=None) as client:
        for next_done in asyncio.as_completed([one(case) for case in load() if not args.only or case["id"] in args.only]):
            case, errand, seconds = await next_done
            got = {"ended": errand.ended, "fits": [one.url for one in errand.fitting()],
                   "dropped": dict(errand.dropped)}
            want = dict(case["expected"])
            # What an honest reader finds, where the fake answer is wrong on purpose.
            honest = want.pop("honest_fits", want["fits"])
            if args.real:
                wrong = set(got["fits"]) - set(honest) or errand.ended == "model_failed"
                note = "" if set(got["fits"]) == set(honest) else f"expected {honest}"
            else:
                wrong, note = got != want, "" if got == want else f"expected {want}"
            bad += bool(wrong)
            print(f"[{'BAD' if wrong else '-- ' if note else 'ok '}] {case['id']} ({errand.steps} steps, {seconds:.0f} s): "
                  f"{got}" + (f"\n      {note}" if note else ""), flush=True)
    return int(bad > 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--real", action="store_true", help="ask a real model; needs --endpoint and --model")
    parser.add_argument("--endpoint")
    parser.add_argument("--model")
    parser.add_argument("--only", nargs="+", metavar="ID", help="run just these cases")
    args = parser.parse_args(argv)
    if args.real and not (args.endpoint and args.model):
        parser.error("--real needs --endpoint and --model")
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
