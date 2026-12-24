"""The profile's pre-model rules, validated on save and applied in order (MT-12, 03 §3.4).

A rule is ``{"match": {"from": "*@bank.dk"}, "then": "important"}`` or a ``subject_regex``; the
first rule whose matcher hits decides and the model is not asked (except ``ask_model``, which
sends the message on to the model). :func:`validate_rules` is what the API calls before it
stores a profile: at most :data:`MAX_RULES` rules, one matcher each, a valid ``then``, and a
regex that finishes on every probe within :data:`REGEX_TIMEOUT_MS`, so a catastrophic pattern
such as ``(a+)+$`` or ``^(x|xx)+y$`` is refused instead of hanging the poller.

Mail is untrusted (06 §6.1): every regex comes from the profile and was checked here, never
from a message. The sender is lowercased and globbed with :func:`fnmatch.fnmatchcase`; the
subject is clipped to :data:`PROBE_CHARS` before it reaches ``re``. Nothing here logs mail or
reaches the network.

Three guards, because no single one is enough:

- a static parse-tree walk refuses repeats whose body can match empty (``(a*)*``), repeats
  nested in repeats (``(a+)+$``), and repeats over an alternation with an empty branch
  (``^(x|xx)+y$``), the shapes simple probes miss;
- validation runs the probes in a helper process that stops each one at
  :data:`REGEX_TIMEOUT_MS` and the whole list at the remaining validation budget, so a pattern
  that hangs is stopped in the helper, not when the parent gives up at :data:`GUARD_SECONDS`;
- a whole validation call has a budget (:data:`VALIDATION_BUDGET_MS`), so 50 slow patterns
  cannot add up to minutes.

At evaluation, regexes are only searched in the main thread, under the same ``setitimer``
(:data:`EVALUATE_TIMEOUT_MS`): a timeout returns no match. Off the main thread no signal timer
can run, so :func:`evaluate` refuses every regex rule and returns no match there rather than
risk a hang on a pattern the static screen cannot classify (``(m|n|mn)*q``). A guard never
decides an item; it only refuses to store a pattern or skips one that misbehaves.
"""

from __future__ import annotations

import importlib
import json
import re
import signal
import subprocess
import sys
import time
import warnings
from collections.abc import Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from fnmatch import fnmatchcase
from threading import current_thread, main_thread

from pydantic import ValidationError

from .models import ExtractedMail, Rule

MAX_RULES = 50
PROBE_CHARS = 1_000
REGEX_TIMEOUT_MS = 50
# The whole of one validate_rules call; beyond it the remaining regexes are refused unrun.
VALIDATION_BUDGET_MS = 300
# Wall-clock room for one helper process to start and import before it runs the regex.
GUARD_SECONDS = 2.0
# At evaluation the same per-search limit applies, in-process when a timer can be set.
EVALUATE_TIMEOUT_MS = 50

# Probes a pattern must survive at validation: long runs that backtrack badly, and subjects
# an alternation or a literal can split in many ways. All at most PROBE_CHARS long.
REGEX_PROBES: tuple[str, ...] = (
    "a" * PROBE_CHARS,
    "a" * (PROBE_CHARS - 1) + "!",
    "x" * (PROBE_CHARS - 1) + "!",
    "ab" * (PROBE_CHARS // 2),
    ("a " * (PROBE_CHARS // 2)),
    "!" * PROBE_CHARS,
)

THEN_VALUES = ("important", "not_important", "ask_model")

# ``sre_parse`` is private and deprecated, but it is the only pure way to see a pattern's
# shape; it is imported once, lazily (``False`` once confirmed absent) and with the warning
# silenced.
_SRE: object = None


@dataclass(frozen=True)
class RuleError:
    """One reason a rule list cannot be saved: the rule's position and a readable message."""

    index: int
    message: str


@dataclass(frozen=True)
class Compilable:
    """A profile rule with its regex compiled once, ready for :func:`evaluate`."""

    rule: Rule
    regex: re.Pattern[str] | None = None


# --- Static shape checks --------------------------------------------------------------------

# The largest width the static screen tracks; a wider body is unbounded for its purpose.
_MAX_WIDTH = 1 << 20
_REPEAT_OPS = ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT")


def _split_alternation(items: Iterable[tuple[object, object]]) -> bool:
    """True when a sequence holds an alternation with a branch matching the empty string."""
    for op, arg in items:
        name = str(op)
        if name == "BRANCH" and isinstance(arg, (tuple, list)) and len(arg) > 1:
            if any(_widths(branch)[0] == 0 for branch in arg[1]):
                return True
        elif name in ("SUBPATTERN", "ATOMIC_GROUP", *_REPEAT_OPS) and _split_alternation(
            # An empty branch can be nested; look through the group's body.
            _body(name, arg)
        ):
            return True
    return False


def _body(name: str, arg: object) -> list[tuple[object, object]]:
    if name in _REPEAT_OPS:
        return arg[2]
    if name == "ATOMIC_GROUP":
        # ATOMIC_GROUP's argument is the subpattern's instruction list itself (no group
        # number or flags), unlike SUBPATTERN's ``(group, add_flags, del_flags, body)``.
        return arg
    if name == "SUBPATTERN":
        return arg[-1]
    return []


def _widths(items: Iterable[tuple[object, object]]) -> tuple[int, int]:
    """The static ``(min, max)`` characters a sequence can consume; a guess, never raised."""
    low, high = 0, 0
    for op, arg in items:
        name = str(op)
        try:
            if name in _REPEAT_OPS:
                lo, hi = arg[0], arg[1]
                body_low, body_high = _widths(_body(name, arg))
                low += min(lo, _MAX_WIDTH) * body_low
                high += _MAX_WIDTH if hi == _MAX_WIDTH else hi * body_high
            elif name == "BRANCH":
                options = [_widths(branch) for branch in arg[1]]
                if options:
                    low += min(option[0] for option in options)
                    high += max(option[1] for option in options)
            elif name in ("SUBPATTERN", "ATOMIC_GROUP"):
                body_low, body_high = _widths(_body(name, arg))
                low += body_low
                high += body_high
            elif name in (
                "IN",
                "ANY",
                "ANY_ALL",
                "NOT_LITERAL",
                "CATEGORY",
                "RANGE",
                "LITERAL",
                "LITERAL_IGNORE",
            ):
                # One character each: the precise set does not matter to the emptiness test.
                low += 1
                high += 1
            # AT, ASSERT, GROUPREF and the rest are not counted; this is a screen, not exact.
        except (IndexError, TypeError, ValueError):
            return low, _MAX_WIDTH
    return min(low, _MAX_WIDTH), min(high, _MAX_WIDTH)


def _unsafe_name(op: object, arg: object, *, inside_repeat: bool) -> str | None:
    """The reason this instruction is risky, or ``None`` when it is not.

    Shape rules:
    - a repeat inside a repeat: nested backtracking (``(a+)+$``, ``(a*)*``);
    - a backreference inside a repeat: unbounded retries;
    - a repeat whose body can match the empty string: empty-loop backtracking;
    - a repeat over an alternation with an empty branch: ``(x|xx)+y$`` ReDoS.
    """
    name = str(op)
    arg = arg if isinstance(arg, (tuple, list)) else ()
    if name in _REPEAT_OPS:
        if inside_repeat:
            return "a repeat inside a repeat"
        body = _body(name, arg)
        if _widths(body)[0] == 0:
            return "a repeat whose body can match empty"
        if _split_alternation(body):
            return "a repeat over an alternation with an empty branch"
        return _walk_first(body, inside_repeat=True)
    if name == "GROUPREF" and inside_repeat:
        return "a backreference inside a repeat"
    if name in ("SUBPATTERN", "ATOMIC_GROUP"):
        return _walk_first(_body(name, arg), inside_repeat=inside_repeat)
    if name == "BRANCH":
        for branch in arg[1]:
            reason = _walk_first(branch, inside_repeat=inside_repeat)
            if reason is not None:
                return reason
    return None


def _walk_first(items: Iterable[tuple[object, object]], *, inside_repeat: bool) -> str | None:
    for op, arg in items:
        reason = _unsafe_name(op, arg, inside_repeat=inside_repeat)
        if reason is not None:
            return reason
    return None


def _sre_parse_module() -> object | None:
    """``sre_parse`` if this Python ships it, else ``None`` (the timed guards still run)."""
    global _SRE
    if _SRE is not None:
        return _SRE or None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            module = importlib.import_module("sre_parse")
    except ImportError:  # pragma: no cover - only on a Python without sre_parse
        _SRE = False
        return None
    _SRE = module
    return module


def _static_problem(pattern_text: str) -> str | None:
    """A shape reason to refuse the pattern, or ``None`` when the tree looks safe.

    A parse or walk error is itself a refusal: a pattern the guard cannot read is not stored.
    """
    module = _sre_parse_module()
    if module is None:  # pragma: no cover - only on a Python without sre_parse
        return None
    try:
        tree = module.parse(pattern_text)  # type: ignore[attr-defined]
        return _walk_first(tree, inside_repeat=False)
    except Exception:  # noqa: BLE001 - an unreadable pattern is refused, never raised
        return "a pattern this guard cannot inspect"


# --- Timed checks ---------------------------------------------------------------------------

_GUARD = """\
import json, re, signal, sys, time

def _alarm(_signum, _frame):
    raise TimeoutError

def _run(compiled, probe, limit_ms):
    signal.setitimer(signal.ITIMER_REAL, limit_ms / 1000)
    try:
        match = compiled.search(probe)
        if match is not None:
            match.group(0), match.end()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)

signal.signal(signal.SIGALRM, _alarm)
pattern, probes, per_probe_ms, budget_ms = json.loads(sys.stdin.read())
try:
    compiled = re.compile(pattern)
except re.error as exc:
    print(json.dumps({"error": str(exc)})); raise SystemExit
remaining = budget_ms
for probe in probes:
    limit = min(per_probe_ms, remaining)
    if limit <= 0:
        print(json.dumps({"slow": "budget"})); raise SystemExit
    started = time.perf_counter()
    try:
        _run(compiled, probe, limit)
    except TimeoutError:
        print(json.dumps({"slow": "deadline"})); raise SystemExit
    remaining -= (time.perf_counter() - started) * 1000
print(json.dumps({"ok": True}))
"""

# Injectable so a test can replace the helper process with one that crashes.
_RUN_HELPER = subprocess.run


def _run_probes(pattern_text: str, budget_ms: int) -> str | None:
    """Run the probes in a helper process; ``None`` only on a clean ``{"ok": true}``.

    Each probe gets at most :data:`REGEX_TIMEOUT_MS` and the list at most the remaining
    ``budget_ms``. A crash, a timeout or any output that is not the explicit success object is
    a refusal, never a pass.
    """
    per_probe = min(REGEX_TIMEOUT_MS, budget_ms)
    payload = json.dumps([pattern_text, list(REGEX_PROBES), per_probe, budget_ms])
    try:
        done = _RUN_HELPER(
            [sys.executable, "-I", "-c", _GUARD],
            input=payload,
            capture_output=True,
            text=True,
            timeout=GUARD_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return f"subject_regex exceeds the {per_probe} ms probe limit"
    if done.returncode != 0:
        return "subject_regex check failed (helper did not finish)"
    try:
        result = json.loads(done.stdout or "")
    except ValueError:
        return "subject_regex check failed (helper output unreadable)"
    if not isinstance(result, dict):
        return "subject_regex check failed (helper output unreadable)"
    if "error" in result:
        return f"subject_regex fails on a probe: {result['error']}"
    if "slow" in result:
        if result["slow"] == "budget":
            return f"subject_regex was not checked within the {budget_ms} ms budget"
        return (
            f"subject_regex backtracks: over {per_probe} ms on a {PROBE_CHARS}-char probe"
        )
    if result.get("ok") is True:
        return None
    return "subject_regex check failed (helper gave no success)"


class _RegexTimeout(Exception):
    """The in-process regex deadline fired."""


def _on_main_thread() -> bool:
    """Signals and ``setitimer`` only reach the main thread."""
    return current_thread() is main_thread()


@contextmanager
def _deadline(ms: int):
    """Run a block with a ``setitimer`` deadline; restore the previous handler and timer.

    The previous SIGALRM handler and any timer already armed are put back afterwards, so this
    never leaves another caller's timer cancelled.
    """
    def _raise(_signum: int, _frame: object) -> None:
        raise _RegexTimeout

    previous_handler = signal.signal(signal.SIGALRM, _raise)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    signal.setitimer(signal.ITIMER_REAL, max(ms, 1) / 1000)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        if previous_timer[0] > 0 or previous_timer[1] > 0:
            signal.setitimer(signal.ITIMER_REAL, *previous_timer)


def _search_timed(compiled: re.Pattern[str], subject: str) -> bool:
    """A search bounded by :data:`EVALUATE_TIMEOUT_MS`, in-process in the main thread.

    Off the main thread no timer can set a deadline, so this refuses: callers that must never
    hang use :func:`_search_bounded`, which refuses off the main thread for the same reason.
    """
    if not _on_main_thread():
        return False
    try:
        with _deadline(EVALUATE_TIMEOUT_MS):
            return compiled.search(subject) is not None
    except _RegexTimeout:
        return False


def _safe(pattern_text: str, budget_ms: int) -> str | None:
    """``None`` when the regex is safe to store and run, else why it is not."""
    if not pattern_text:
        return "subject_regex must not be empty"
    try:
        re.compile(pattern_text)
    except re.error as exc:
        return f"subject_regex does not compile: {exc}"
    problem = _static_problem(pattern_text)
    if problem is not None:
        return f"subject_regex is unsafe: {problem}"
    return _run_probes(pattern_text, budget_ms)


# --- Validation -----------------------------------------------------------------------------


def _check_match(index: int, match: dict, budget_ms: int) -> list[RuleError]:
    """One rule's matcher: exactly one supported field, a safe regex when it is a regex."""
    chosen = [
        name for name in ("from", "from_domain", "subject_regex") if match.get(name) is not None
    ]
    if not chosen:
        return [RuleError(index, "match needs one of from or subject_regex")]
    if len(chosen) > 1:
        return [RuleError(index, "match needs exactly one of from or subject_regex")]
    name = chosen[0]
    value = match[name]
    if name == "from_domain":
        # The model carries this field; the ticket's rules use ``from`` alone.
        return [RuleError(index, "match.from_domain is not supported; use from")]
    if not isinstance(value, str) or not value.strip():
        return [RuleError(index, f"match.{name} must be a non-empty string")]
    if name == "subject_regex":
        problem = _safe(value, budget_ms)
        if problem is not None:
            return [RuleError(index, problem)]
    return []


def _dict_errors(index: int, raw: dict) -> list[RuleError]:
    """The pydantic errors of a raw rule dict, validated as it is.

    ``extra="forbid"`` then rejects an unknown top-level, match or ``rule`` key; validating a
    reconstructed ``{"match", "then"}`` would have hidden them.
    """
    try:
        Rule.model_validate(raw)
    except ValidationError as exc:
        return [
            RuleError(
                index,
                f"{'.'.join(str(part) for part in error.get('loc', ())) or 'rule'}: "
                f"{error.get('msg', 'invalid')}",
            )
            for error in exc.errors()
        ]
    return []


def validate_rules(rules: object) -> list[RuleError]:
    """The problems with a profile's rule list, empty when it can be saved (03 §3.4).

    Accepts models or plain dicts, so the API can check a request body before it is parsed.
    One malformed rule never raises: its position is reported and the next one is checked.
    Regexes share :data:`VALIDATION_BUDGET_MS`; once it is spent, later ones are refused unrun.
    """
    if rules is None:
        return []
    if not isinstance(rules, Sequence) or isinstance(rules, (str, bytes)):
        return [RuleError(0, "rules must be a list")]
    if len(rules) > MAX_RULES:
        return [RuleError(0, f"at most {MAX_RULES} rules are allowed")]

    errors: list[RuleError] = []
    budget_left = VALIDATION_BUDGET_MS
    for index, raw in enumerate(rules):
        if isinstance(raw, Rule):
            then, match = raw.then, raw.match.model_dump(by_alias=True)
        elif isinstance(raw, dict):
            problems = _dict_errors(index, raw)
            if problems:
                errors.extend(problems)
                continue
            then, match = raw.get("then"), raw.get("match")
        else:
            errors.append(RuleError(index, "rule must be an object"))
            continue
        if then not in THEN_VALUES:
            # A model guarantees the enum; a dict is checked above, so this is belt and braces.
            errors.append(
                RuleError(index, "then must be one of important, not_important, ask_model")
            )
        if not isinstance(match, dict):
            errors.append(RuleError(index, "match must be an object"))
            continue
        if match.get("subject_regex") is not None and budget_left <= 0:
            errors.append(
                RuleError(index, "subject_regex was not checked: the validation budget is spent")
            )
            continue
        started = time.monotonic()
        errors.extend(_check_match(index, match, max(budget_left, 1)))
        budget_left -= int((time.monotonic() - started) * 1000)
    return errors


# --- Evaluation -----------------------------------------------------------------------------


def _compiled(rules: Iterable[Rule]) -> list[Compilable]:
    ready: list[Compilable] = []
    for rule in rules:
        regex = None
        if rule.match.subject_regex is not None:
            try:
                regex = re.compile(rule.match.subject_regex)
            except re.error:
                regex = None
        ready.append(Compilable(rule, regex))
    return ready


def evaluate(
    rules: Sequence[Rule] | Sequence[Compilable], mail: ExtractedMail
) -> tuple[int, str] | None:
    """The first rule that matches ``mail`` as ``(index, then)``; ``None`` when none does.

    Rules are tried in order, so the list order is the priority. A malformed regex or a bad
    rule skips itself instead of raising; pass :func:`compiled` output to compile regexes once
    per tick instead of once per message. Each regex search is bounded: a pattern that runs
    past :data:`EVALUATE_TIMEOUT_MS` is treated as no match, never as a hang.
    """
    entries: Sequence[Compilable] = (
        rules  # type: ignore[assignment]
        if all(isinstance(entry, Compilable) for entry in rules)
        else _compiled(rules)  # type: ignore[arg-type]
    )
    sender = (mail.from_addr or "").strip().lower()
    subject = (mail.subject or "")[:PROBE_CHARS]
    for index, entry in enumerate(entries):
        if _matches(entry, sender, subject):
            return index, entry.rule.then
    return None


def _matches(entry: Compilable, sender: str, subject: str) -> bool:
    """One rule against an already lowercased sender and a clipped subject."""
    match = entry.rule.match
    if match.from_ is not None:
        return bool(sender) and fnmatchcase(sender, match.from_.strip().lower())
    if entry.regex is None:
        return False
    return _search_bounded(entry.regex, subject)


def _search_bounded(compiled: re.Pattern[str], subject: str) -> bool:
    """A regex search that cannot hang: no match off the main thread.

    A ``setitimer`` only fires in the main thread, and the static screen cannot classify every
    slow pattern (``(m|n|mn)*q`` is clean by shape but backtracks badly), so a search anywhere
    else is refused rather than run unbounded. In the main thread it runs under the deadline;
    any unexpected error is also no match.
    """
    if not _on_main_thread():
        return False
    try:
        return _search_timed(compiled, subject)
    except (re.error, RecursionError):
        return False


def match_reason(rule: Rule) -> str:
    """The canned reason a rule hit stores (03 §3.4), e.g. ``Matched your rule: from *@bank.dk``."""
    if rule.match.from_ is not None:
        return f"Matched your rule: from {rule.match.from_}"
    if rule.match.subject_regex is not None:
        return f"Matched your rule: subject ~ {rule.match.subject_regex}"
    return "Matched your rule"
