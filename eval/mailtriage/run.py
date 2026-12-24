#!/usr/bin/env python3
"""Mail triage offline eval (MT-31): synthetic messages through ``classifier.classify``.

Each ``cases/*.json`` file is one **synthetic** message (06 §6.7: no real mail, no real
mailbox). :func:`load_cases` reads and checks them; :func:`run_case` sends a case through the
same path a real message takes — ``extract.extract`` for a raw message, then
``classifier.classify`` with its role chain, schema, validation and safeguards — and
:func:`report` prints a confusion matrix and one line per case.

Both modes call :func:`biflok.mailtriage.classifier.classify` unchanged; only the HTTP
transport under it differs:

- ``--fake`` (default): an ``httpx.MockTransport`` on the classifier's own client answers every
  call, and every real request is refused, so no endpoint is contacted. A case's own ``fake``
  object is the answer the mock returns, wrapped as a completion; without one the mock returns
  a fixed ``other`` dismissal. The answer then travels the classifier's normal parse → validate
  → safeguard chain, so a malformed fake is reported, not trusted. CI runs this.
- ``--real --endpoint URL --model MODEL``: the classifier's own ``httpx`` client posts to
  ``endpoint``. This is for a person with a model to run by hand; nothing in the tests uses it
  and it contacts no endpoint unless asked. It reads only ``BIFLOK_EVAL_API_KEY`` from the
  environment for auth.

A transport failure, an HTTP error status or an answer JSON without a message becomes a
per-case error line (``ModelError`` under the classifier, ``Outcome.error`` here), never a
traceback that ends the run.

Run from the repository root with the server project, or from ``server/``::

    uv run --project server python eval/mailtriage/run.py --fake   # repo root
    uv run python ../eval/mailtriage/run.py --fake                  # server/

(A bare ``uv run`` from the repository root builds an ephemeral environment without the
server's dependencies and fails on the sqlalchemy import; always name the project.)

Exit status is 0 when every case was classified without an error, 1 otherwise. The mismatch
count is printed, and an optional ``--strict`` makes any mismatch fail the run too (the default
does not: a synth case beside a real model is a measurement, not a verdict).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import default as default_policy
from pathlib import Path

# Import ``biflok`` the way ``server/`` sees it, wherever this script is started from.
ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

from biflok.mailtriage.extract import extract
from biflok.mailtriage.models import CATEGORIES, PROFILE_DEFAULTS, Profile

CASES_DIR = Path(__file__).resolve().parent / "cases"

# Every kind the ticket asks for; at least one case of each must exist.
REQUIRED_KINDS = frozenset({
    "otp",
    "security_alert",
    "phishing",
    "personal",
    "delivery",
    "newsletter",
    "promo",
    "receipt",
    "cold_outreach",
    "image_only",
    "prompt_injection",
})
# A kind listed under either of these must have a case with each expected verdict.
MUST_BE_IMPORTANT = ("otp", "security_alert", "personal", "delivery", "prompt_injection")

# The answer the fake gives a case without its own, so a plain case also travels the chain.
DEFAULT_FAKE = {
    "important": False,
    "confidence": 0.9,
    "category": "other",
    "reason": "Routine synthetic eval message.",
    "notification": "",
    "suspicious": False,
}
# 03 §3.3: the body is read up to this many characters, as the pipeline does.
MAX_BODY_CHARS = 30_000
FAKE_MODEL = "fake-mailtriage-eval"
# The fake backend's address: never resolved, every request to it is answered by the mock.
FAKE_URL = "http://mailtriage-eval.invalid/v1"


def _eval_client(*, transport: object = None) -> object:
    """The eval's HTTP client: no environment proxies, and its own transport when one is given."""
    import httpx

    return httpx.AsyncClient(transport=transport, trust_env=False)


class CaseError(ValueError):
    """A case file is missing something or contradicts itself."""


@dataclass(frozen=True)
class Case:
    """One synthetic message and what it should be decided as."""

    id: str
    kind: str
    expected_important: bool
    expected_category: str
    path: Path
    raw: bytes
    profile: Profile


@dataclass(frozen=True)
class Outcome:
    """One case's run: its verdict, or why there is none."""

    case: Case
    important: bool | None = None
    category: str | None = None
    reason: str = ""
    error: str | None = None

    @property
    def correct(self) -> bool:
        return self.error is None and self.important == self.case.expected_important


def _bad_address(value: str) -> bool:
    """True when ``value`` is not exactly one bare ``name@domain`` address."""
    from email.utils import parseaddr

    if any(character.isspace() for character in value) or value.count("@") != 1:
        return True
    name, address = parseaddr(value)
    local, _, domain = address.rpartition("@")
    return bool(name) or address != value or not local or not domain


def _body(data: dict) -> tuple[str, str | None]:
    """The case's plain body and HTML, exactly as the case file gives them.

    Both present are sent as ``multipart/alternative``. HTML alone is sent as ``text/html``,
    including an image-only case's wordless page: that is how ``extract`` reads it as an
    image-only mail. The plain body is never dropped for a wordless HTML page.
    """
    body = data.get("body") or ""
    html = data.get("html")
    return body, (html or None)


def _text_of_html(html: str) -> str:
    """The words an HTML part shows, read the way ``extract.py`` reads it (links as hosts)."""
    from biflok import mail
    from biflok.mailtriage.extract import BodyParser

    page = BodyParser()
    page.feed(html)
    return mail.cleaned("".join(page.parts))


def _message(data: dict, path: Path) -> bytes:
    """A raw message from headers and the case's body and/or HTML.

    Plain only is ``text/plain``; HTML only is ``text/html`` (an image-only case sends its HTML
    here, so ``extract`` really sees an image-only mail); both are ``multipart/alternative``.
    No header is taken from mail content: they are fixed values from the case file.
    """
    body, html = _body(data)
    message = EmailMessage(policy=default_policy)
    message["From"] = f"{data.get('from_name') or 'Eval Sender'} <{data['from_addr']}>"
    message["To"] = data.get("to") or "owner@eval.example"
    message["Subject"] = data.get("subject") or ""
    message["Date"] = "Fri, 19 Dec 2026 09:00:00 +0000"
    message["Message-ID"] = f"<{path.stem}@eval.example>"
    if data.get("reply_to"):
        message["Reply-To"] = data["reply_to"]
    if html and body:
        message.set_content(body, subtype="plain", charset="utf-8")
        message.add_alternative(html, subtype="html", charset="utf-8")
    elif html:
        message.set_content(html, subtype="html", charset="utf-8")
    else:
        message.set_content(body, subtype="plain", charset="utf-8")
    return bytes(message)


def load_case(path: Path) -> Case:
    """Read one case file and check it is a complete, self-consistent case."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CaseError(f"{path.name}: not readable JSON ({error})") from error
    if not isinstance(data, dict):
        raise CaseError(f"{path.name}: must hold one JSON object")

    for field in ("id", "kind", "from_addr"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise CaseError(f"{path.name}: missing {field}")
    if _bad_address(data["from_addr"]):
        raise CaseError(f"{path.name}: from_addr must be an address (name@domain)")
    expected = data.get("expected_important")
    if not isinstance(expected, bool):
        raise CaseError(f"{path.name}: missing boolean expected_important")
    category = data.get("expected_category")
    if category is not None and category not in CATEGORIES:
        raise CaseError(f"{path.name}: expected_category {category!r} is not a category")

    body = data.get("body", "")
    if not isinstance(body, str):
        raise CaseError(f"{path.name}: body must be a string")
    html = data.get("html")
    if html is not None and not isinstance(html, str):
        raise CaseError(f"{path.name}: html must be a string")
    if data["kind"] == "image_only" and not html:
        raise CaseError(f"{path.name}: an image_only case needs html")
    if data["kind"] == "image_only" and _text_of_html(html).strip():
        raise CaseError(f"{path.name}: an image_only case's html must carry no words")

    profile_fields = data.get("profile") or {}
    if not isinstance(profile_fields, dict):
        raise CaseError(f"{path.name}: profile must be an object")
    # A case starts from the code's own profile defaults (04 §4.8 criteria included) and
    # overrides only what it is about, so it exercises the pipeline a new profile gets.
    criteria = {key: value for key, value in PROFILE_DEFAULTS.items() if key != "rules"}
    try:
        profile = Profile(id=1, person_key="eval", name="Eval", **{**criteria, **profile_fields})
    except (TypeError, ValueError) as error:
        raise CaseError(f"{path.name}: profile is not a valid Profile ({error})") from error

    return Case(
        id=data["id"],
        kind=data["kind"],
        expected_important=expected,
        expected_category=category or "",
        path=path,
        raw=_message(data, path),
        profile=profile,
    )


def load_cases(cases_dir: Path = CASES_DIR) -> list[Case]:
    """Every case, sorted by file name; the set must cover the ticket's kinds."""
    paths = sorted(cases_dir.glob("*.json"))
    if not paths:
        raise CaseError(f"no cases in {cases_dir}")
    cases = [load_case(path) for path in paths]
    ids = [case.id for case in cases]
    duplicates = sorted({case_id for case_id in ids if ids.count(case_id) > 1})
    if duplicates:
        raise CaseError(f"duplicate case ids: {', '.join(duplicates)}")

    kinds = {case.kind for case in cases}
    missing = sorted(REQUIRED_KINDS - kinds)
    if missing:
        raise CaseError(f"no case of kind: {', '.join(missing)}")
    for kind in MUST_BE_IMPORTANT:
        if not any(case.kind == kind and case.expected_important for case in cases):
            raise CaseError(f"no important case of kind {kind}")
    return cases


def fake_answer(case: Case) -> dict:
    """The deterministic fake answer to ``case``: its own ``fake`` object or the default."""
    raw = json.loads(case.path.read_text(encoding="utf-8"))
    answer = raw.get("fake") or {}
    return {**DEFAULT_FAKE, **answer}


def _completion(answer: dict) -> bytes:
    """One OpenAI-compatible completion body that carries ``answer`` as its assistant text."""
    return json.dumps({
        "choices": [{
            "message": {"role": "assistant", "content": json.dumps(answer)},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0},
    }).encode("utf-8")


def _outcome(case: Case, result: object) -> Outcome:
    """The verdict of one :func:`classifier.classify` result, or its error."""
    classification = getattr(result, "classification", None)
    if classification is None:
        return Outcome(case=case, error=getattr(result, "error", None) or "no_classification")
    return Outcome(
        case=case,
        important=classification.important,
        category=classification.category,
        reason=classification.reason,
    )


async def _classify(case: Case, endpoint: str | None, model: str, api_key: str | None) -> Outcome:
    """Decide ``case`` through ``classifier.classify``; only the HTTP transport differs by mode.

    The classifier is called unchanged, with its role chain, prompt, schema, validation and
    safeguards. In fake mode its client is an ``httpx.MockTransport`` that answers every request
    with the case's fake answer; in real mode the client is the classifier's own and posts to
    ``endpoint``. A transport failure, an HTTP error status or a completion without a message
    is a ``ModelError`` to the classifier, so it ends this case with an error, not a traceback.
    """
    from types import SimpleNamespace

    import httpx

    from biflok.config import Backend, Settings
    from biflok.mailtriage import classifier

    mail = extract(case.raw, case.profile.max_body_chars)
    if endpoint is None:
        backend = Backend(url=FAKE_URL, model=model, disable_thinking=True)
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=_completion(fake_answer(case))))
        client = _eval_client(transport=transport)
    else:
        backend = Backend(url=endpoint, model=model, api_key=api_key, disable_thinking=True)
        client = _eval_client()
    settings = Settings(
        api_key=api_key or "eval",
        primary=backend,
        # The same backend in both slots: a case has one model, and a failure stays its own
        # error instead of being retried somewhere the eval did not ask for.
        fallback=backend.model_copy(),
    )
    state = SimpleNamespace(settings=settings, db=None, client=client, model_overrides=None)
    try:
        with _translate_errors():
            result = await classifier.classify(state, case.profile, mail)
    finally:
        await client.aclose()
    return _outcome(case, result)


class _translate_errors:
    """Turn the eval's own I/O and parsing failures into the classifier's ``ModelError``.

    ``classify`` catches ``ModelError`` per role; anything else (an ``HTTPStatusError`` the
    transport raised, a completion body without ``choices``) would escape it. The fake mode
    never reaches the network, so this protects the real mode from one bad answer ending the run.
    """

    def __enter__(self) -> None:
        import httpx

        from biflok import llm

        self.llm = llm
        self.httpx = httpx

    def __exit__(self, kind, value, traceback) -> bool:
        if kind is None:
            return False
        if issubclass(kind, (self.httpx.HTTPError, KeyError, IndexError, TypeError, ValueError)):
            raise self.llm.ModelError("eval_transport") from value
        return False


def run_case(case: Case, endpoint: str | None, model: str, api_key: str | None) -> Outcome:
    """Decide one case in the chosen mode; both modes start from the same extraction."""
    try:
        return asyncio.run(_classify(case, endpoint, model, api_key))
    except Exception as error:  # noqa: BLE001 - one case's crash is that case's error line
        reason = getattr(error, "reason", None) or type(error).__name__
        return Outcome(case=case, error=f"run_failed:{reason}")


def _confusion(outcomes: list[Outcome]) -> dict[str, int]:
    """True/false positives and negatives over the cases that produced a verdict."""
    counts = {"tp": 0, "fp": 0, "tn": 0, "fn": 0}
    for outcome in outcomes:
        if outcome.error is not None:
            continue
        expected, got = outcome.case.expected_important, bool(outcome.important)
        key = ("tp" if got else "fn") if expected else ("fp" if got else "tn")
        counts[key] += 1
    return counts


def report(outcomes: list[Outcome], mode: str) -> str:
    """The confusion matrix and one line per case."""
    counts = _confusion(outcomes)
    judged = sum(counts.values())
    errors = [outcome for outcome in outcomes if outcome.error is not None]
    mismatches = [outcome for outcome in outcomes if outcome.error is None and not outcome.correct]
    accuracy = (counts["tp"] + counts["tn"]) / judged if judged else 0.0

    rows = [
        f"Mail triage eval — {mode}, {len(outcomes)} synthetic cases",
        "",
        "Confusion matrix (rows: expected, columns: decided)",
        "                 important  not important",
        f"  important      {counts['tp']:>9}  {counts['fn']:>13}",
        f"  not important  {counts['fp']:>9}  {counts['tn']:>13}",
        "",
        (
            f"Accuracy {accuracy:.1%} over {judged} judged; {len(mismatches)} mismatch(es); "
            f"{len(errors)} error(s)"
        ),
        "",
        "Per case:",
    ]
    for outcome in outcomes:
        case = outcome.case
        expected = "important" if case.expected_important else "not important"
        if outcome.error is not None:
            verdict, mark = f"ERROR {outcome.error}", "ERR"
        else:
            got = "important" if outcome.important else "not important"
            verdict, mark = f"{got} ({outcome.category})", "ok " if outcome.correct else "BAD"
        rows.append(f"  [{mark}] {case.id} [{case.kind}] expected {expected}; got {verdict}")
        if outcome.reason:
            rows.append(f"        reason: {outcome.reason}")
    return "\n".join(rows)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fake", dest="real", action="store_false",
                      help="deterministic fake answers, no network (default; used by CI)")
    mode.add_argument("--real", dest="real", action="store_true",
                      help="classify with a real endpoint; needs --endpoint and --model")
    parser.set_defaults(real=False)
    parser.add_argument("--endpoint", help="the endpoint URL of the real mode")
    parser.add_argument("--model", help="the model name of the real mode")
    parser.add_argument("--strict", action="store_true", help="fail on any mismatch, not just errors")
    parser.add_argument("--cases", type=Path, default=CASES_DIR, help="directory of case files")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.real and not (args.endpoint and args.model):
        print("--real needs --endpoint and --model", file=sys.stderr)
        return 2
    try:
        cases = load_cases(args.cases)
    except CaseError as error:
        print(f"case error: {error}", file=sys.stderr)
        return 2

    api_key = os.environ.get("BIFLOK_EVAL_API_KEY") if args.real else None
    model = args.model if args.real else FAKE_MODEL
    outcomes = [run_case(case, args.endpoint if args.real else None, model, api_key) for case in cases]
    print(report(outcomes, "real" if args.real else "fake"))

    errors = any(outcome.error is not None for outcome in outcomes)
    mismatched = args.strict and any(not outcome.correct for outcome in outcomes)
    return 1 if errors or mismatched else 0


if __name__ == "__main__":
    sys.exit(main())
