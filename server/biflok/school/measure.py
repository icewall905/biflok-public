"""Phase 0 of Night School: are the turns the detectors flag really mistakes?

    python -m biflok.school.measure sample --person KEY > turns.json    # where the database is
    python -m biflok.school.measure judge turns.json                    # anywhere
    python -m biflok.school.measure report turns.json

``sample`` only reads. It takes flagged and unflagged turns, half of each, from the person named and from
voices nobody recognised; turns of other people, and turns that used mail or health, are left out. No model
is asked. ``judge`` shows the turns in mixed order without saying which were flagged, so the answer is not
led. The file holds household words: keep it out of the repository, and delete it afterwards.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import unicodedata

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ..db import database_url
from .detect import Finding, Record, findings

# The gate of phase 0 in night-school-plan/PLAN.md.
MIN_PRECISION, MIN_CAUSES = 0.7, 20
SIZE = 100
CLIP = 600
VERDICTS = {"y": "mistake", "n": "fine", "s": "unsure"}

ROWS = """
    SELECT t.id, t.created_at, t.outcome, t.duration_ms, t.spans, t.messages::jsonb AS messages,
        l.label, f.turn_id IS NOT NULL AS marked
    FROM turns t
    LEFT JOIN turn_labels l ON l.turn_id = t.id
    LEFT JOIN turn_followups f ON f.turn_id = t.id
    WHERE t.source = 'stream' AND t.messages IS NOT NULL
        AND t.created_at >= now() - make_interval(days => :days)
        AND COALESCE(t.messages::jsonb #>> '{context,principal,person_key}', :person) = :person
        AND COALESCE(t.messages::jsonb ->> 'input', '') <> ''
        AND NOT (CAST(t.created_at AT TIME ZONE :zone AS date) = ANY(CAST(:skipped AS date[])))
    ORDER BY t.id
"""


def record(row) -> Record:
    messages = row["messages"]
    context = messages.get("context") or {}
    place = context.get("satellite_id") or context.get("device_id") or context.get("conversation_id") or ""
    return Record(
        id=row["id"], at=row["created_at"], place=place, said=str(messages.get("input") or ""),
        reply=str(messages.get("output") or ""), outcome=row["outcome"], duration_ms=row["duration_ms"] or 0.0,
        silent=bool(messages.get("silent")), spans=row["spans"] or [],
        diagnostics=messages.get("diagnostics") or [], label=row["label"], marked=row["marked"],
    )


async def load(engine: AsyncEngine, person: str, days: int, skipped: list[date], zone: str) -> list[Record]:
    async with engine.connect() as connection:
        await connection.execute(text("SET TRANSACTION READ ONLY"))
        rows = (await connection.execute(text(ROWS), {
            "person": person, "days": days, "skipped": skipped, "zone": zone})).mappings().all()
    return [record(row) for row in rows]


def tools_of(item: Record) -> list[str]:
    """What the turn did, one short line for each tool."""
    return [f"{row['stage'][5:]} {row.get('target') or ''} {row.get('status') or ''}".replace("  ", " ").strip()
            for row in item.diagnostics if str(row.get("stage") or "").startswith("tool.")]


def case(finding: Finding) -> dict:
    item, after = finding.record, finding.following
    return {
        "id": item.id, "at": item.at.isoformat(), "place": item.place, "said": item.said[:CLIP],
        "reply": "" if item.silent else item.reply[:CLIP], "silent": item.silent,
        "seconds": round(item.duration_ms / 1000, 1), "did": tools_of(item),
        "next": {"said": after.said[:CLIP], "after_seconds": round((after.at - item.at).total_seconds())}
        if after else None,
        "causes": [signal.cause for signal in finding.signals], "verdict": None,
    }


def sample(found: list[Finding], size: int = SIZE, seed: int = 0) -> dict:
    """Half flagged and half unflagged turns, in mixed order, with the counts to weigh them by."""
    chance = random.Random(seed)
    flagged = [item for item in found if item.signals]
    clean = [item for item in found if not item.signals]
    chosen = [*chance.sample(flagged, min(size // 2, len(flagged))),
              *chance.sample(clean, min(size - size // 2, len(clean)))]
    chance.shuffle(chosen)
    causes = Counter(signal.cause for item in flagged for signal in item.signals)
    return {"turns": len(found), "flagged": len(flagged), "causes": dict(causes.most_common()),
            "cases": [case(item) for item in chosen]}


def printable(value: str) -> str:
    """Words from a turn without control characters, so they cannot drive the terminal."""
    return "".join(char if unicodedata.category(char)[0] != "C" else " " for char in value)


def show(item: dict, number: int, total: int) -> str:
    lines = [f"\n--- {number} of {total} · {item['at'][:16].replace('T', ' ')} · {item['place']} · {item['seconds']} s",
             f"Said:   {item['said']}",
             "Biflok: (stayed silent)" if item["silent"] else f"Biflok: {item['reply'] or '(nothing)'}"]
    if item["did"]:
        lines.append("Did:    " + "; ".join(item["did"]))
    if item["next"]:
        lines.append(f"Then:   {item['next']['said']} ({item['next']['after_seconds']} s later)")
    return "\n".join(line if line.startswith("\n") else printable(line) for line in lines)


def save(path: Path, data: dict) -> None:
    """Replace the file in one step, readable by its owner only."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=1)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def judge(path: Path, prompt: Callable[[str], str], say: Callable[[str], None]) -> dict:
    """Ask about every turn without a verdict, saving after each one."""
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data["cases"]
    try:
        for number, item in enumerate(cases, 1):
            if item["verdict"]:
                continue
            say(show(item, number, len(cases)))
            while (word := prompt("Did Biflok get this wrong? (y, n, s = can't tell, q = stop) ").strip().casefold()
                   ) not in VERDICTS:
                if word == "q":
                    raise EOFError
            item["verdict"] = VERDICTS[word]
            save(path, data)
    except EOFError:
        say("\nStopped. Start again to go on.")
    return data


@dataclass(frozen=True)
class Score:
    turns: int
    flagged: int
    judged_flagged: int
    right: int
    judged_clean: int
    missed: int
    causes: int
    left: int

    @property
    def precision(self) -> float:
        return self.right / self.judged_flagged if self.judged_flagged else 0.0

    @property
    def miss_rate(self) -> float:
        return self.missed / self.judged_clean if self.judged_clean else 0.0

    @property
    def mistake_rate(self) -> float:
        """The share of all turns that went wrong, each half weighed by how common it is."""
        share = self.flagged / self.turns if self.turns else 0.0
        return self.precision * share + self.miss_rate * (1 - share)

    @property
    def passed(self) -> bool:
        return not self.left and self.precision >= MIN_PRECISION and self.causes >= MIN_CAUSES

    def report(self) -> str:
        gate = ("not finished: %d turns left" % self.left) if self.left else ("passed" if self.passed else "failed")
        return "\n".join([
            f"{self.flagged} of {self.turns} turns were flagged.",
            f"Flagged and really wrong: {self.right} of {self.judged_flagged} "
            f"({self.precision:.0%}, needs {MIN_PRECISION:.0%})",
            f"Not flagged but wrong:    {self.missed} of {self.judged_clean} ({self.miss_rate:.0%})",
            f"Different causes seen:    {self.causes} (needs {MIN_CAUSES})",
            f"Estimated share of turns that go wrong: {self.mistake_rate:.0%}",
            f"Gate: {gate}",
        ])


def score(data: dict) -> Score:
    flagged = [item for item in data["cases"] if item["causes"]]
    clean = [item for item in data["cases"] if not item["causes"]]
    wrong = [item for item in flagged if item["verdict"] == "mistake"]

    def judged(items: list[dict]) -> int:
        return sum(item["verdict"] in {"mistake", "fine"} for item in items)

    return Score(
        turns=data["turns"], flagged=data["flagged"], judged_flagged=judged(flagged), right=len(wrong),
        judged_clean=judged(clean), missed=sum(item["verdict"] == "mistake" for item in clean),
        # A turn often has several signals for one fault, so it counts once, by all of them together.
        causes=len({tuple(sorted(item["causes"])) for item in wrong}),
        left=sum(not item["verdict"] for item in data["cases"]),
    )


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    taking = commands.add_parser("sample", help="write turns to judge to standard output")
    taking.add_argument("--person", required=True, help="person key whose own turns may be read")
    taking.add_argument("--days", type=int, default=30)
    taking.add_argument("--size", type=int, default=SIZE)
    taking.add_argument("--seed", type=int, default=0)
    taking.add_argument("--skip-day", type=date.fromisoformat, action="append", default=[], metavar="YYYY-MM-DD",
                        help="leave out a day of testing (repeatable)")
    taking.add_argument("--counts", action="store_true", help="write only the counts, no words from any turn")
    for name, words in (("judge", "answer for each turn"), ("report", "count the answers")):
        commands.add_parser(name, help=words).add_argument("file", type=Path)
    return parser.parse_args(argv)


async def take(args: argparse.Namespace) -> dict:
    engine = create_async_engine(database_url())
    try:
        found = findings(await load(engine, args.person, args.days, args.skip_day,
                                    os.environ.get("BIFLOK_TIMEZONE") or "UTC"))
    finally:
        await engine.dispose()
    data = sample(found, args.size, args.seed)
    return {key: value for key, value in data.items() if key != "cases"} if args.counts else data


def main(argv: list[str] | None = None) -> int:
    args = arguments(argv)
    if args.command == "sample":
        json.dump(asyncio.run(take(args)), sys.stdout, ensure_ascii=False, indent=1)
        print()
        return 0
    data = judge(args.file, input, print) if args.command == "judge" else json.loads(
        args.file.read_text(encoding="utf-8"))
    print("\n" + score(data).report())
    return 0


if __name__ == "__main__":
    sys.exit(main())
