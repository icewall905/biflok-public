"""Output guard for Hale's chat replies (04 §4.8, HB-16).

A pure port of n8n's "Clean Output" code node (``reference/n8n-live/chat_cleanoutput.js``):
no I/O, no model call, no database and no mutated globals, so tests fix ``turn_date`` and
construct :class:`ToolCallRecord` lists by hand. HB-19 calls :func:`guard` after the tool
turn and drives the one retry from its :meth:`GuardResult.retry_reason`.

Every rule carries the regression it was written for:

* ``422955`` — a router JSON object was sent to her as the answer;
* ``423171`` — a tool call written out as ``<tool_calls>`` text never ran;
* ``428963`` — several JSON objects, one per line, let through and copied next turn;
* ``422736`` — the same paragraph redrafted five times inside one reply;
* ``375176`` — "Logged it as your dinner" with no tool call at all;
* ``2026-09-21`` — a photo logged to 19/09 while the thread was about 19/09, not today;
* ``412742``/``422730`` — failed tools, then an empty reply that read as a glitch;
* ``HG-14`` — "Cleared the whole shopping list" after no clear call, or after a clear that
  left items behind (the bulk clears loop per-item deletes and can end ``partial``).

Where the plan deliberately differs from the JavaScript, the docstring or a comment says so:

* the claim check returns ``retry_reason="claim"`` on the first pass and, on the retry
  (``is_retry=True``), replaces the offending sentence with an honest "I didn't save that";
  a reply that only mentions an ingredient being added ("Added sugar should be limited") is
  advice, not a claim;
* a standalone JSON object or array naming a tool call is classified ``leak`` rather than
  plain machine output, so the fallback says nothing was saved or proposed;
* a write on another day appends ``📅 Saved on Fri 19/12, not today. Say so if that's
  wrong.`` visibly;
* there is exactly one retry per turn: a :class:`GuardResult` with ``is_retry`` False and a
  ``retry_reason`` is the only thing HB-19 may retry, and a retry may only happen when
  :attr:`GuardResult.can_retry` is true (nothing was written this turn, so the second pass
  cannot double-log — n8n's rule);
* mixed read/write health tools (ids not in the read list, e.g. ``health.facts``) count as
  potential writes, mirroring n8n's "anything not read-only is a write" test, unless the
  call's ``action`` is one of the tool's read actions (``tools.health.READ_ACTIONS``).

Notes are typed :class:`GuardNote` entries carrying the evidence for each change the guard
made to the text, plus the retry/fallback reasons, so HB-19 can log them and the note-taker
can see what was flagged.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from ..tools.health import reads_only

__all__ = [
    "FAILED_TOOLS_TEXT",
    "FAILED_LOOKUP_TEXT",
    "LEAKED_CALL_TEXT",
    "APOLOGY_TEXT",
    "NOTHING_PLANNED_TEXT",
    "NOTHING_SAVED_TEXT",
    "CLAIM_HONEST_TEXT",
    "CLEAR_HONEST_TEXT",
    "RETRY_REASONS",
    "GuardNote",
    "GuardNoteKind",
    "GuardResult",
    "ToolCallRecord",
    "is_write",
    "guard",
]

RetryReason = Literal["machine", "leak", "failed", "claim", "empty"]
RETRY_REASONS: tuple[str, ...] = ("machine", "leak", "failed", "claim", "empty")

# n8n's fixed fallbacks (chat_cleanoutput.js:192-202), unchanged in wording.
FAILED_TOOLS_TEXT = (
    "That did not go through - {tools} {were} rejected {times}, so nothing was saved. "
    "Send it again and I will retry."
)
FAILED_LOOKUP_TEXT = "I could not look up that - {tools} failed. Ask again and I will retry."
LEAKED_CALL_TEXT = (
    "That did not go through - I wrote the action out instead of doing it, so nothing was "
    "saved or proposed. Send it again and I will retry."
)
APOLOGY_TEXT = "Sorry - I lost my train of thought there. Say that again?"

# n8n's system checks (chat_cleanoutput.js:92-93, :109) and the plan's honest claim text.
NOTHING_PLANNED_TEXT = (
    "⚠️ System check: nothing was put on the meal planning page this turn. "
    "Say yes and I will propose it."
)
NOTHING_SAVED_TEXT = "⚠️ System check: nothing was saved this turn."
CLAIM_HONEST_TEXT = "I didn't save that - nothing was written to your log this turn."
CLEAR_HONEST_TEXT = "I didn't clear all of it - some items may still be there."

# Every Biflok health tool is ``health.*`` (06 §6.1). Pure read tools are listed; anything
# else (food/weight/workout/plan/dinner/shopping/... writes and mixed read/write ids) is a
# write, mirroring n8n's "not READ_ONLY" test.
_HEALTH_READ_IDS = frozenset({
    "health.context", "health.profile_get", "health.weight_trend", "health.food_search",
    "health.food_resolve", "health.day_log", "health.daily_summaries", "health.saved_foods",
    "health.micronutrients", "health.wellness", "health.workouts", "health.training_load",
    "health.workout_plan_get", "health.meal_plan", "health.dinners", "health.board",
    "health.reports", "health.report_detailed", "health.knowledge_search", "health.goals",
    "health.lifehub", "health.offers",
})
# Non-health tools in the health pack that only read (ids from tools/ and chat_cleanoutput.js:133).
_READ_TOOL_IDS = frozenset({
    "web_search", "web.fetch", "weather", "notify.decide", "calculator.evaluate",
    "recipes.scale", "calendar.agenda", "calendar.search", "browser.read",
    "pantry.inventory", "pantry.locations", "pantry.expiring", "pantry.low_stock",
    "pantry.shopping", "pantry.recipes", "pantry.recipe", "pantry.meal_plan", "pantry.cook",
    "pantry.recipe_shopping_preview",
})
_FOOD_WRITE_IDS = frozenset({"health.food_log", "health.food_amend"})
_PLANNING_WORDS = re.compile(r"propos|board|planning", re.IGNORECASE)


def is_write(tool_id: str, args: Any = None) -> bool:
    """A call that may change something: any non-read tool id (n8n's non-read test), except
    a read action of a mixed read/write tool (``health.shopping`` ``gap``, ``health.cycle``
    ``status``, ...), decided by ``tools.health.READ_ACTIONS`` (HB-38 review)."""
    if tool_id in _HEALTH_READ_IDS or tool_id in _READ_TOOL_IDS or tool_id.startswith("mcp."):
        # An MCP source only ever registers read tools (tools/providers/mcp_client.py).
        return False
    return not reads_only(tool_id, args if isinstance(args, dict) else {})


@dataclass(frozen=True)
class ToolCallRecord:
    """One tool call of the turn, as HB-19 records it while wrapping the registry.

    ``tool_id`` is the Biflok id (``health.food_log``, ``web.fetch``); :func:`is_write`
    decides reads. ``ok`` is the tool result's own success flag (``ok: true`` in n8n's
    observation, or a clean return with no error). ``verified`` means a read-back confirmed
    the effect (the new entry's id or the changed day); n8n could not know this, so the
    guard never requires it — :attr:`GuardResult.wrote` counts successful writes and
    ``verified`` is exposed for the note-taker's ``writes`` lines and HB-19's logging.
    ``args`` are the call's arguments. ``result_ref`` is a short reference to the result (an
    entry id, ``"meal_plan 2026-12-21"``); it is the first place a date is looked for, then
    ``args``.
    """

    tool_id: str
    ok: bool
    verified: bool
    args: dict[str, Any] = field(default_factory=dict)
    result_ref: str = ""

    @property
    def write(self) -> bool:
        return is_write(self.tool_id, self.args)

    @property
    def write_ok(self) -> bool:
        """A write that succeeded (what n8n's ``wrote`` and ``did`` mean)."""
        return self.write and self.ok


GuardNoteKind = Literal[
    "retry",  # retry_reason set by n8n's retry block
    "machine", "leak",  # machine output or a leaked call was cut
    "control",  # think/control tokens or a HANDOFF block were stripped
    "unwrapped",  # a JSON-wrapped answer was unwrapped
    "redraft",  # a repeated paragraph was cut
    "stage",  # a stage direction was dropped
    "nothing_done",  # ... and the system check note says nothing was
    "claim",  # a claimed write had no successful write behind it
    "clear_claim",  # a claimed bulk clear had no complete clear call behind it (HG-14)
    "honest_claim",  # after the retry: the claim was replaced with the honest text
    "wrong_day",  # a write landed on another day; the visible date note was added
    "fallback",  # the fixed failure/apology text replaced an unusable reply
]


@dataclass(frozen=True)
class GuardNote:
    """One thing the guard flagged or changed; ``detail`` holds the evidence."""

    kind: GuardNoteKind
    detail: str = ""


@dataclass(frozen=True)
class GuardResult:
    """What HB-19 sends and remembers for the turn.

    ``text`` is the reply to send (empty only when a retry is requested). ``retry_reason``
    is one of :data:`RETRY_REASONS` while HB-19 should run the turn once more, and ``None``
    when ``text`` is a usable answer. ``notes`` are the typed log entries.
    ``is_retry`` says which pass this was. ``wrote``/``verified`` summarise the successful
    writes of the turn (the note-taker's ``writes`` lines hang off this). ``can_retry`` is
    False when nothing was written this turn, because a second pass could double-log
    (n8n's rule, chat_cleanoutput.js:173-176); HB-19 may retry only when
    ``can_retry and retry_reason is not None and not is_retry``.
    """

    text: str
    retry_reason: RetryReason | None = None
    notes: tuple[GuardNote, ...] = ()
    is_retry: bool = False
    wrote: bool = False
    verified: bool = False

    @property
    def can_retry(self) -> bool:
        """A retry is allowed only before one has run and when nothing was written
        (n8n: "only when nothing was written this turn, so the second pass cannot
        double-log"). HB-19 retries iff ``result.can_retry and result.retry_reason``."""
        return not self.is_retry and not self.wrote

    def note_kinds(self) -> tuple[str, ...]:
        return tuple(note.kind for note in self.notes)


# --- Pure text rules ---------------------------------------------------------------------

_HANDOFF = re.compile(r"\n*^HANDOFF:[\s\S]*$", re.MULTILINE | re.IGNORECASE)
_THINK = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_CHANNEL = re.compile(r"<\|channel\|>[\s\S]*?<\|channel\|>")
_TOOL_CALL_TOKEN = re.compile(r"<\|tool_call\|>[\s\S]*?<\|tool_call\|>")
_CONTROL_TOKEN = re.compile(r"<\|[^>]{0,40}\|>")
_JSON_FIELDS = ("message", "output", "answer", "reply")
_MACHINE_HEAD = re.compile(r"^[\[{]")
_MACHINE_TAIL = re.compile(r"[\]}]$")
_LEAKED = re.compile(
    r"</?tool_calls?\b|<function=|<\|tool_call"
    r'|"(?:function|name|tool|tool_name)"\s*:\s*"[A-Za-z0-9_.-]+"\s*,[\s\S]{0,60}'
    r'"arguments"\s*:',
    re.IGNORECASE,
)
_ARGUMENTS = re.compile(r'"arguments"\s*:')
_STAGE = re.compile(
    r"^[ \t]*[*_]*\((?:i(?:'m| am) )?"
    r"(?:propos|putting|adding|logging|saving|planning|updating|recording)[^)\n]*\)[*_]*[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
# A sentence claiming something was written or planned. n8n anchored the claim to a
# first-person/sentence-start marker (JS :107); the plan adds added/saved/planned/proposed
# and the copula ("Dinner is logged"). Sentence-initial "Added" needs an object or a
# destination so ordinary advice ("Added sugar should be limited") is not a claim.
_CLAIM = re.compile(
    r"(?:"
    r"\bi(?:['’]ve|['’]m|\s+have|\s+am)?\s+(?:just\s+|now\s+|already\s+)?"
    r"(?:logged|added|saved|proposed|planned)\b"
    r"|(?:^|[.!?;:]\s*|[—–-]\s+)(?:just\s+|now\s+|already\s+)?(?:"
    r"(?:logged|saved|proposed|planned)\b"
    r"|added(?=\s+(?:it|them|that|this|those|these|a|an|the|to|for|your|some|\d))"
    r")"
    r"|\b(?:is|are|was|were|has been|have been|['’]s)\s+"
    r"(?:now\s+|already\s+|just\s+)?(?:logged|saved|proposed|planned)\b"
    r")",
    re.IGNORECASE,
)
_NEGATED = re.compile(
    r"\b(?:nothing|not|never|no|none|didn['’]?t|don['’]?t|doesn['’]?t|haven['’]?t|"
    r"hasn['’]?t|hadn['’]?t|wasn['’]?t|weren['’]?t|isn['’]?t|aren['’]?t|cannot|can['’]?t|"
    r"won['’]?t|wouldn['’]?t|shouldn['’]?t|couldn['’]?t)\b",
    re.IGNORECASE,
)
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# HG-14: a sentence claiming a whole list or week was cleared ("Cleared the whole shopping
# list", "I've emptied your list", "Your meal plan for the week is now clear", "Jeg har
# ryddet indkøbslisten"). A single removal ("Removed the milk") is not a bulk claim.
_CLEAR_VERB = r"(?:cleared|emptied|wiped|removed|deleted|ryddet|tømt|slettet|fjernet)"
_BULK_CLEAR = re.compile(
    rf"\b{_CLEAR_VERB}\b[^.!?\n]{{0,40}}\b(?:whole|entire|all|everything|every|alt|alle|hele)\b"
    rf"|\b(?:whole|entire|hele)\b[^.!?\n]{{0,40}}\b{_CLEAR_VERB}\b"
    r"|\b(?:cleared|emptied|wiped|ryddet|tømt)\s+(?:out\s+)?(?:\w+\s+){0,3}"
    r"(?:list|week|indkøbslisten|listen|ugen)\b"
    r"|\b(?:list|plan|week|listen|indkøbslisten|madplanen|ugen)\s+(?:is|er)\s+(?:now|nu)\s+"
    r"(?:empty|clear|cleared|tom)\b",
    re.IGNORECASE,
)


def _words(paragraph: str) -> set[str]:
    """Lowercased Unicode letters/digits of length > 2 after punctuation is dropped."""
    text = "".join(
        ch if (ch.isalnum() or ch.isspace()) else " " for ch in paragraph.lower())
    return {word for word in text.split() if len(word) > 2}


def _parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def _strip_controls(text: str, notes: list[GuardNote]) -> str:
    original = text
    text = _HANDOFF.sub("", text)
    for pattern in (_THINK, _CHANNEL, _TOOL_CALL_TOKEN, _CONTROL_TOKEN):
        text = pattern.sub("", text)
    if text != original:
        notes.append(GuardNote("control", "think blocks, control tokens or HANDOFF removed"))
    return text.strip()


def _unwrap(text: str, notes: list[GuardNote]) -> tuple[str, str | None]:
    """Unwrap ``{"message": ...}``-style answers (the JS runs this before the machine
    check, chat_cleanoutput.js:19-25); anything else that parses as an object or array is
    machine output: ``("", <reason>)``.

    A home-grown ``[/tmp/foo]`` that starts with a bracket is prose and fails the parse.
    """
    if (_MACHINE_HEAD.match(text) and _MACHINE_TAIL.search(text)
            and (text.startswith("{") or text.endswith("]"))):
        parsed = _parse_json(text)
        if isinstance(parsed, dict):
            for key in _JSON_FIELDS:
                value = parsed.get(key)
                if isinstance(value, str) and value.strip():
                    notes.append(GuardNote("unwrapped", f"JSON wrapper field {key!r}"))
                    return value.strip(), None
        if parsed is not None:
            # A call object ({"tool": ..., "arguments": ...}) on one line is still a leak.
            if _ARGUMENTS.search(text) and re.search(
                    r'"(?:function|name|tool|tool_name)"\s*:', text):
                notes.append(GuardNote("leak", "single JSON call object"))
                return "", "leak"
            notes.append(GuardNote("machine", "JSON object or array"))
            return "", "machine"
    return text, None


def _machine(text: str, notes: list[GuardNote]) -> tuple[str, str | None]:
    """Return ``(text, retry_reason)``; leaked or per-line machine output becomes empty."""
    if _LEAKED.search(text):
        notes.append(GuardNote("leak", "tool call written out as text"))
        return "", "leak"
    lines = [line.strip() for line in re.split(r"\n+", text) if line.strip()]
    if len(lines) > 1 and all(
            _MACHINE_HEAD.match(line) and _MACHINE_TAIL.search(line) and _line_is_json(line)
            for line in lines):
        if _ARGUMENTS.search(text):
            notes.append(GuardNote("leak", "one JSON call per line"))
            return "", "leak"
        notes.append(GuardNote("machine", "one JSON object per line"))
        return "", "machine"
    return text, None


def _line_is_json(line: str) -> bool:
    if not (line.startswith("{") or (line.startswith("[") and line.endswith("]"))):
        return False
    return _parse_json(line) is not None


def _cut_redrafts(text: str, notes: list[GuardNote]) -> str:
    paragraphs = re.split(r"\n{2,}", text)
    seen: list[set[str]] = []
    for index, paragraph in enumerate(paragraphs):
        current = _words(paragraph)
        if len(current) < 10:
            continue
        duplicate = any(
            len(current & earlier) / (len(current) + len(earlier) - len(current & earlier)) >= 0.5
            for earlier in seen)
        if duplicate:
            notes.append(GuardNote("redraft", f"paragraph {index} repeats an earlier one"))
            return "\n\n".join(paragraphs[:index]).strip()
        seen.append(current)
    return text


def _stage(
        text: str, calls: list[ToolCallRecord], notes: list[GuardNote]) -> str:
    directions = _STAGE.findall(text)
    if not directions:
        return text
    text = re.sub(r"\n{3,}", "\n\n", _STAGE.sub("", text)).strip()
    notes.append(GuardNote("stage", "stage direction dropped"))
    if not any(call.write_ok for call in calls):
        planning = any(_PLANNING_WORDS.search(d) for d in directions)
        text = (text + "\n\n" + (NOTHING_PLANNED_TEXT if planning else NOTHING_SAVED_TEXT)).strip()
        notes.append(GuardNote("nothing_done", "statement" if planning else "saved"))
    return text


def _sentences(text: str) -> list[str]:
    return [part for part in (s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text)) if part]


def _claims_sentence(sentence: str) -> bool:
    return bool(_CLAIM.search(sentence) and not _NEGATED.search(sentence))


def _claimed(text: str, calls: list[ToolCallRecord]) -> bool:
    """A sentence claims a write or a plan with no successful write behind it (375176).

    n8n answered a plan with the visible "nothing was saved" note; the plan makes the same
    case a claim retry. The copula ("Dinner is logged") is a claim; a negated sentence
    ("Nothing was saved this turn") is not.
    """
    if any(call.write_ok for call in calls):
        return False
    return any(_claims_sentence(sentence) for sentence in _sentences(text))


def _complete_clear(call: ToolCallRecord) -> bool:
    """A bulk clear that went through in full (not ``partial``, see ``chat._record``)."""
    bulk = call.tool_id == "health.meal_plan_clear_week" or (
        call.tool_id == "health.shopping" and call.args.get("action") == "clear")
    return bulk and call.write_ok and not call.result_ref.startswith("partial")


def _clear_claimed(text: str, calls: list[ToolCallRecord]) -> bool:
    """A sentence claims a whole list or week was cleared with nothing behind it: no write
    at all, or a bulk clear that ended ``partial``. Other successful writes (single removes)
    are trusted like :func:`_claimed` trusts them, so "Removed all three" after three
    removes stands."""
    if any(_complete_clear(call) for call in calls):
        return False
    partial = any(call.write_ok and call.result_ref.startswith("partial") for call in calls)
    if not partial and any(call.write_ok for call in calls):
        return False
    return any(_BULK_CLEAR.search(s) and not _NEGATED.search(s) for s in _sentences(text))


def _honest_clears(text: str) -> str:
    kept = [s for s in _sentences(text) if not (_BULK_CLEAR.search(s) and not _NEGATED.search(s))]
    return "\n\n".join([CLEAR_HONEST_TEXT, *kept]).strip()


def _honest_claims(text: str) -> str:
    """Replace the sentence(s) holding a claim with the honest line (after the retry)."""
    kept = [s for s in _sentences(text) if not _claims_sentence(s)]
    return "\n\n".join([CLAIM_HONEST_TEXT, *kept]).strip()


def _day_of(call: ToolCallRecord) -> str | None:
    """The day a food write landed on: first ISO date in ``result_ref`` (where it was
    actually stored), else a ``date``/``day``/``log_date`` argument."""
    found = re.search(r"\d{4}-\d{2}-\d{2}", call.result_ref)
    if found:
        return found.group(0)
    for key in ("date", "day", "log_date"):
        value = call.args.get(key)
        if isinstance(value, str) and _ISO_DATE.match(value.strip()):
            return value.strip()
    return None


def _weekday(day: str) -> str:
    parsed = date.fromisoformat(day)
    # English three-letter weekday, independent of the process locale (n8n's en-GB).
    return ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[parsed.weekday()]


def _wrong_days(
        text: str, calls: list[ToolCallRecord], turn_date: date, notes: list[GuardNote]) -> str:
    others = sorted({
        day for call in calls
        if call.write_ok and call.tool_id in _FOOD_WRITE_IDS
        and (day := _day_of(call)) is not None and day != turn_date.isoformat()
    })
    if not others:
        return text
    shown = ", ".join(f"{_weekday(day)} {day[8:10]}/{day[5:7]}" for day in others)
    notes.append(GuardNote("wrong_day", shown))
    if all(day[8:10] + "/" + day[5:7] in text for day in others):
        # The reply already said the day; only point out that it is not today (2026-09-21
        # said "19/09 snack" in passing and nobody caught it).
        return text + "\n\n📅 That was not today. Say so if that's wrong."
    return text + f"\n\n📅 Saved on {shown}, not today. Say so if that's wrong."


# --- The guard ---------------------------------------------------------------------------

def guard(
    reply: str, calls: list[ToolCallRecord], turn_date: date, *, is_retry: bool = False,
) -> GuardResult:
    """Clean Hale's ``reply`` against this turn's ``calls`` (04 §4.8).

    Pure: ``turn_date`` is the day the person is talking about. First pass (``is_retry``
    False) either returns a usable answer or ``text=""`` with a ``retry_reason``; the
    retry pass (``is_retry`` True) never asks for another retry — it answers with the fixed
    fallbacks. Exactly one retry per turn is possible because :attr:`GuardResult.can_retry`
    forbids a second pass.
    """
    notes: list[GuardNote] = []
    text = _strip_controls(str(reply or ""), notes)
    text, reason = _unwrap(text, notes)
    if text:
        text, reason = _machine(text, notes)
    if text:
        text = _cut_redrafts(text, notes)
        text = _stage(text, calls, notes)
    wrote = any(call.write_ok for call in calls)
    verified = any(call.write_ok and call.verified for call in calls)
    base = dict(is_retry=is_retry, wrote=wrote, verified=verified)

    if not text:
        failed = [call for call in calls if not call.ok]
        tried = any(call.write for call in calls)
        if not is_retry and not wrote:
            reason = reason or ("failed" if failed else "empty")
            notes.append(GuardNote("retry", reason))
            return GuardResult("", reason, tuple(notes), **base)  # type: ignore[arg-type]
        names = list(dict.fromkeys(call.tool_id for call in failed))
        notes.append(GuardNote("fallback", reason or "empty"))
        if failed and not wrote:
            tools = " and ".join(names)
            if tried:
                were = "were" if len(names) > 1 else "was"
                times = "once" if len(failed) == 1 else f"{len(failed)} times"
                return GuardResult(
                    FAILED_TOOLS_TEXT.format(tools=tools, were=were, times=times),
                    None, tuple(notes), **base)
            return GuardResult(FAILED_LOOKUP_TEXT.format(tools=tools), None, tuple(notes), **base)
        if reason == "leak":
            return GuardResult(LEAKED_CALL_TEXT, None, tuple(notes), **base)
        return GuardResult(APOLOGY_TEXT, None, tuple(notes), **base)

    if _claimed(text, calls):
        if not is_retry:
            notes.append(GuardNote("claim", "claimed a write with no successful write"))
            notes.append(GuardNote("retry", "claim"))
            return GuardResult("", "claim", tuple(notes), **base)  # type: ignore[arg-type]
        notes.append(GuardNote("honest_claim", "claim replaced after the retry"))
        text = _honest_claims(text)
    if _clear_claimed(text, calls):
        if not is_retry and not wrote:
            notes.append(GuardNote("clear_claim", "claimed a bulk clear with no complete clear"))
            notes.append(GuardNote("retry", "claim"))
            return GuardResult("", "claim", tuple(notes), **base)  # type: ignore[arg-type]
        # A partial clear wrote something, so no retry may run: say what is true instead.
        notes.append(GuardNote("clear_claim", "bulk clear claim replaced"))
        text = _honest_clears(text)
    text = _wrong_days(text, calls, turn_date, notes)
    return GuardResult(text, None, tuple(notes), **base)
