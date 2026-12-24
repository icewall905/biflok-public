"""Find the turns that probably went wrong, from what each turn left in its own record.

Code only: no model reads a turn here. A signal is a reason to look, not a verdict. How often
it is right is what phase 0 of Night School measures (``school.measure``).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from difflib import SequenceMatcher
import json
import re

from ..recall_feedback import is_correction

# What the person says or does next counts for this long.
NEXT = timedelta(seconds=60)
SLOW_MS = 8_000.0
# A request this short is often meant twice: "next", "volume up".
REPEAT_WORDS = 3
REPEAT_RATIO = 0.8
# A turn that ended this way went as it should, or the person ended it.
FINE = frozenset({"ok", "handed_off", "disconnected"})
STEP_PROBLEMS = frozenset({"error", "failed", "partial", "unverified", "uncertain", "denied", "stuck"})
# Steps nobody hears about: a failed read-ahead costs a little time and nothing else.
QUIET_STEPS = frozenset({"prefill", "turn"})
# Whole-turn, waiting and milestone rows, which would always win as "the slow step".
NOT_A_CAUSE = frozenset({"turn", "hold", "first_token", "first_reply_token", "first_audio"})
# Mail and health belong to one person and are never looked at.
PRIVATE = ("tool.mail.", "context.mail", "tool.health.", "context.health", "route.health")
MEANT = re.compile(r"^\W*(?:i (?:said|meant|asked)|that's not what i|jeg (?:sagde|mente))\b", re.I)
GAVE_UP = re.compile(
    r"\b(?:i (?:couldn't|could not|can't|cannot|wasn't able to|was unable to|didn't (?:catch|get|find))|"
    r"i'm (?:not able|unable) to|something went wrong|"
    r"jeg (?:kunne|kan) (?:desværre )?ikke|det lykkedes ikke)\b", re.I)
OPPOSITE = {"on": "off", "off": "on"}


@dataclass(frozen=True)
class Record:
    """One stored turn, with only what the detectors and the person judging it need."""

    id: int
    at: datetime
    place: str
    said: str
    reply: str
    outcome: str
    duration_ms: float
    silent: bool = False
    spans: Sequence[dict] = ()
    diagnostics: Sequence[dict] = ()
    label: str | None = None
    marked: bool = False


@dataclass(frozen=True)
class Signal:
    """Why a turn looks wrong. ``cause`` is the same for turns that failed the same way."""

    kind: str
    detail: str = ""

    @property
    def cause(self) -> str:
        return f"{self.kind}:{self.detail}" if self.detail else self.kind


@dataclass(frozen=True)
class Finding:
    record: Record
    signals: tuple[Signal, ...] = field(default=())
    following: Record | None = None


def is_private(record: Record) -> bool:
    """Whether a turn touched mail or health."""
    stages = [str(row.get("stage") or "") for row in (*record.spans, *record.diagnostics)]
    return any(stage.startswith(PRIVATE) for stage in stages)


def words(value: str) -> list[str]:
    return re.findall(r"\w+", value.replace("\u2019", "'").casefold())


def repeats(first: str, second: str) -> bool:
    """Whether the second request asks for the first one again."""
    before, after = words(first), words(second)
    if min(len(before), len(after)) < REPEAT_WORDS:
        return False
    return SequenceMatcher(None, before, after, autojunk=False).ratio() >= REPEAT_RATIO


def switches(record: Record) -> dict[str, str]:
    """The lamps this turn turned on or off, and which way."""
    found = {}
    for row in record.diagnostics:
        if row.get("stage") != "tool.light_control" or row.get("status") != "applied":
            continue
        try:
            arguments = json.loads(row.get("arguments") or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(arguments, dict) and arguments.get("action") in OPPOSITE and row.get("target"):
            found[str(row["target"])] = arguments["action"]
    return found


def undone(record: Record, following: Record) -> bool:
    before, after = switches(record), switches(following)
    return any(after.get(target) == OPPOSITE[action] for target, action in before.items())


def slowest(record: Record) -> str:
    """The step that took longest, or nothing when the turn has no timed steps."""
    timed = [row for row in record.spans if row.get("stage") not in NOT_A_CAUSE]
    if not timed:
        return ""
    return str(max(timed, key=lambda row: float(row.get("duration_ms") or 0)).get("stage") or "")


def signals(record: Record, following: Record | None = None) -> tuple[Signal, ...]:
    """Every reason to look at this turn. ``following`` is the next turn in the same place."""
    found: list[Signal] = []
    if record.marked:
        found.append(Signal("marked"))
    if record.label == "overheard" and not record.silent:
        found.append(Signal("answered_overheard"))
    if record.label == "addressed" and record.silent:
        found.append(Signal("ignored_person"))
    if record.outcome not in FINE:
        found.append(Signal("failed", record.outcome))
    for row in record.spans:
        stage, outcome = str(row.get("stage") or ""), str(row.get("outcome") or "")
        if stage == "tool_claim":
            found.append(Signal("false_claim", outcome))
        elif stage == "route.conversation" and outcome == "unavailable":
            found.append(Signal("router_away"))
        elif outcome in STEP_PROBLEMS and stage not in QUIET_STEPS:
            found.append(Signal("step", f"{stage}:{outcome}"))
    if record.duration_ms > SLOW_MS:
        found.append(Signal("slow", slowest(record)))
    if not record.silent and GAVE_UP.search(record.reply.replace("\u2019", "'")):
        found.append(Signal("gave_up"))
    if following is not None and following.at - record.at <= NEXT:
        if is_correction(following.said) or MEANT.match(following.said.replace("\u2019", "'")):
            found.append(Signal("corrected"))
        elif repeats(record.said, following.said):
            found.append(Signal("repeated"))
        if undone(record, following):
            found.append(Signal("undone"))
    return tuple(dict.fromkeys(found))


def findings(records: Iterable[Record]) -> list[Finding]:
    """Every turn with its signals and what followed it, oldest first. Private turns are left out."""
    ordered = sorted((row for row in records if not is_private(row)), key=lambda row: (row.at, row.id))
    following: dict[str, Record] = {}
    result = []
    for record in reversed(ordered):
        after = following.get(record.place)
        near = after if after is not None and after.at - record.at <= NEXT else None
        result.append(Finding(record, signals(record, near), near))
        following[record.place] = record
    return result[::-1]
