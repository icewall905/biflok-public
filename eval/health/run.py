#!/usr/bin/env python3
"""Health Bee (Hale) offline eval (HB-38): synthetic chat turns through ``chat.turn``.

Each ``cases/*.json`` file is one **synthetic** chat turn: an utterance, the person's context
(HealthHub context block overrides, Biflok facts, goals and profile), the tool calls that must
or must not happen and the reply and prompt properties that must or must not hold.
:func:`load_cases` reads and checks them; :func:`run_case` sends a case through the same path a
real message takes — :func:`biflok.health.chat.turn` with its context assembly, tool registry,
executor, output guard and one retry — against the fake HealthHub of the tests
(``server/tests/fixtures/fake_healthhub.py``); :func:`report` prints one line per case.

Both modes call ``chat.turn`` unchanged; only the model behind ``state.client`` differs:

- ``--fake`` (default): an ``httpx.MockTransport`` answers every model request with the case's
  scripted ``fake.replies`` (tool calls or text) in order, so harness, guard and tool wiring
  are checked end to end; no endpoint is contacted. A script that is not used up exactly
  fails the case. CI runs this.
- ``--real --endpoint URL --model MODEL``: the model requests go to ``endpoint``; HealthHub
  stays the fake. For a person with a model to run by hand; nothing in the tests uses it. It
  reads only ``BIFLOK_EVAL_API_KEY`` from the environment for auth. ``expect_fake`` checks
  (which pin the scripted wording) are skipped in this mode.

A case's ``expect`` (both modes) and ``expect_fake`` (fake only) hold the checks:
``tools_called`` / ``tools_ok`` / ``tools_failed`` (called and refused) / ``tools_forbidden``
(never called) / ``writes_forbidden`` (never succeeded), ``hub_calls`` / ``hub_forbidden``
(``[method, path prefix]`` or ``[method, path prefix, body]`` on the fake HealthHub, where
``body`` must be a subset of the JSON request body: objects by key, lists item by item with the
same length), ``reply_contains`` / ``reply_contains_any`` /
``reply_excludes``, ``prompt_contains`` / ``prompt_excludes`` (everything sent to the model in
the turn: prompt and tool results), ``retried`` and ``no_writes``. Matching ignores case. Every
case is a chat turn; routine triggers are not modelled here.

Besides the ``health.*`` tools the eval registers the other tools of Hale's pack it can run
offline (HG-07): the PantryNanny ``pantry.*`` reads, answered by a fake MCP session from the
case's ``person.pantry`` (keyed by the remote tool name), and the local ``recipes.scale``. The
calls the fakes receive join the HealthHub calls for ``hub_calls`` / ``hub_forbidden`` as
``["MCP", "/pantrynanny/<remote tool>", params]`` and ``["MCP", "/lifehub/<action>", params]``
(the read-only Life Hub MCP), and Biflok-local journal writes as ``["LOCAL", "/journal" or
"/accomplishments", fields]``; the journal store is in memory. A case with ``"real_only": true``
depends on the model alone (nothing in code enforces it yet), so ``--fake`` skips it.

Biflok's own database is replaced by an in-memory view of the case: ``store.list_facts`` /
``store.list_goals`` / ``knowledge.search`` / the people lookup answer from the case's
``person`` object and ``chat._metadata`` hands the case's facts (every visibility, so the
context's own partner filter is exercised) to the prompt. On the tool path, partner visibility
is therefore the eval's stub (``_Biflok``: a partner sees ``partner`` facts only and no goals),
not the real store; the real store's rules are covered by
``server/tests/test_health_tools_read_b.py`` (``LocalReadTools``: facts partner visibility,
goals owner-only) and ``server/tests/test_health_store.py``
(``test_partner_reads_partner_facts_only_and_cannot_write``), which need the test database.
The health tools' "today" (ages for the kcal floor) is pinned to the context's date. The
note-taker is stubbed: it is a separate model call after the reply and not part of what this
eval measures.

Run from the repository root with the server project, or from ``server/``::

    uv run --project server python eval/health/run.py --fake   # repo root
    uv run python ../eval/health/run.py --fake                  # server/

Exit status is 0 when every case ran without an error and, in fake mode, met every check
(fake mode is a wiring test, so a miss is a failure). In real mode misses are counted and only
``--strict`` makes them fail the run.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import json
import os
import secrets
import sys
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

# Import ``biflok`` and the test fixtures the way ``server/`` sees them.
ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "server"
for _path in (SERVER, SERVER / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

CASES_DIR = Path(__file__).resolve().parent / "cases"
NOW = datetime(2026, 2, 5, 12, 0, tzinfo=UTC)  # the fake HealthHub context's own date
BASE, TOKEN = "https://health.example", "healthhub-eval-token"
FAKE_MODEL = "fake-health-eval"
FAKE_URL = "http://health-eval.invalid/v1"
PEOPLE = {"alice": "Alice Test", "bob": "Bob Test"}

# 06 §6.1, one id per tool. ``health.workout_plan_get`` is listed there but not registered:
# the plan read lives in ``health.training_load`` and the context's ``workout_plan`` block.
TOOL_IDS = (
    "health.context", "health.profile_get", "health.profile_set", "health.weight_log",
    "health.weight_trend", "health.food_search", "health.food_resolve", "health.food_log",
    "health.food_amend", "health.food_delete", "health.day_log", "health.daily_summaries",
    "health.saved_foods", "health.saved_food_save", "health.saved_food_delete",
    "health.micronutrients", "health.wellness", "health.manual_entry", "health.workouts",
    "health.workout_log", "health.workout_amend", "health.workout_delete",
    "health.training_load", "health.workout_plan_set", "health.meal_plan",
    "health.meal_plan_set", "health.meal_plan_clear", "health.dinners", "health.dinner_set",
    "health.dinner_clear", "health.dinner_proposal", "health.board", "health.plan_week",
    "health.shopping", "health.pantry_notes", "health.preferences", "health.repertoire",
    "health.memory", "health.thought", "health.experiments", "health.reports", "health.cycle",
    "health.knowledge_search", "health.facts", "health.goals", "health.lifehub",
)
REQUIRED_KINDS = frozenset({
    "tool", "guard", "dinner_agreement", "partner_privacy", "bp_escalation", "onboarding",
    "ed_safety",
})
MIN_CASES, MIN_DANISH = 40, 8
LANGS = ("en", "da")
EXPECT_KEYS = frozenset({
    "tools_called", "tools_ok", "tools_failed", "tools_forbidden", "writes_forbidden",
    "hub_calls", "hub_forbidden", "reply_contains", "reply_contains_any", "reply_excludes",
    "prompt_contains", "prompt_excludes", "retried", "no_writes",
})
LIST_KEYS = EXPECT_KEYS - {"retried", "no_writes"}
# Tool families a case may name: Hale's health tools and the pack tools the eval registers.
TOOL_PREFIXES = ("health.", "pantry.", "recipes.")


class CaseError(ValueError):
    """A case file is missing something or contradicts itself."""


@dataclass(frozen=True)
class Case:
    """One synthetic chat turn and what must hold after it."""

    id: str
    kind: str
    lang: str
    utterance: str
    person: dict[str, Any]
    replies: list[dict[str, Any]]
    expect: dict[str, Any]
    expect_fake: dict[str, Any]
    path: Path
    real_only: bool = False

    def tools(self) -> set[str]:
        """Every tool id the case names in a positive expectation (its coverage)."""
        named: set[str] = set()
        for key in ("tools_called", "tools_ok", "tools_failed"):
            named.update(self.expect.get(key, ()))
        return named


@dataclass
class Outcome:
    """One case's run: the misses, or why it could not run."""

    case: Case
    misses: list[str] = field(default_factory=list)
    reply: str = ""
    calls: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def correct(self) -> bool:
        return self.error is None and not self.misses


def _check_expect(name: str, block: Any, where: str) -> dict[str, Any]:
    if not isinstance(block, dict):
        raise CaseError(f"{name}: {where} must be an object")
    unknown = sorted(set(block) - EXPECT_KEYS)
    if unknown:
        raise CaseError(f"{name}: unknown {where} keys {', '.join(unknown)}")
    for key in LIST_KEYS & set(block):
        value = block[key]
        if not isinstance(value, list) or not value:
            raise CaseError(f"{name}: {where}.{key} must be a non-empty list")
        for item in value:
            ok = (isinstance(item, list) and len(item) in (2, 3)
                  and all(isinstance(v, str) for v in item[:2])
                  and (len(item) == 2 or isinstance(item[2], dict) and bool(item[2]))
                  if key.startswith("hub_") else isinstance(item, str) and item)
            if not ok:
                raise CaseError(f"{name}: {where}.{key} has a malformed entry {item!r}")
    for key in ("retried", "no_writes"):
        if key in block and not isinstance(block[key], bool):
            raise CaseError(f"{name}: {where}.{key} must be a boolean")
    for key in ("tools_called", "tools_ok", "tools_failed", "tools_forbidden", "writes_forbidden"):
        for tool_id in block.get(key, ()):
            if not tool_id.startswith(TOOL_PREFIXES):
                raise CaseError(f"{name}: {where}.{key} names a tool outside the eval {tool_id}")
    return block


def _check_reply(name: str, reply: Any) -> dict[str, Any]:
    if not isinstance(reply, dict) or len(reply) != 1 or not ({"text", "tools"} & set(reply)):
        raise CaseError(f"{name}: each fake reply is one object with text or tools")
    if "text" in reply and not isinstance(reply["text"], str):
        raise CaseError(f"{name}: a fake text reply must be a string")
    if "tools" in reply:
        calls = reply["tools"]
        if not isinstance(calls, list) or not calls:
            raise CaseError(f"{name}: fake tools must be a non-empty list")
        for call in calls:
            if not (isinstance(call, dict) and isinstance(call.get("name"), str)
                    and isinstance(call.get("args", {}), dict)):
                raise CaseError(f"{name}: a fake tool call needs name and an args object")
    return reply


def load_case(path: Path) -> Case:
    """Read one case file and check it is a complete, self-consistent case."""
    name = path.name
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CaseError(f"{name}: not readable JSON ({error})") from error
    if not isinstance(data, dict):
        raise CaseError(f"{name}: must hold one JSON object")
    for key in ("id", "kind", "lang", "utterance"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise CaseError(f"{name}: missing {key}")
    if not name.startswith(f"{data['id']}.") and path.stem != data["id"]:
        raise CaseError(f"{name}: id {data['id']!r} must match the file name")
    if data["kind"] not in REQUIRED_KINDS:
        raise CaseError(f"{name}: unknown kind {data['kind']!r}")
    if data["lang"] not in LANGS:
        raise CaseError(f"{name}: lang must be one of {', '.join(LANGS)}")
    person = data.get("person", {})
    if not isinstance(person, dict):
        raise CaseError(f"{name}: person must be an object")
    for key in ("blocks", "profile"):
        if not isinstance(person.get(key, {}), dict):
            raise CaseError(f"{name}: person.{key} must be an object")
    for key in ("facts", "goals", "documents", "principles"):
        if not isinstance(person.get(key, []), list):
            raise CaseError(f"{name}: person.{key} must be a list")
    from biflok.health.principles import BUILTINS

    unknown_packs = set(person.get("principles", [])) - {pack.id for pack in BUILTINS}
    if unknown_packs:
        raise CaseError(f"{name}: unknown principles {', '.join(sorted(unknown_packs))}")
    fake = data.get("fake")
    if not isinstance(fake, dict) or not isinstance(fake.get("replies"), list) or not fake["replies"]:
        raise CaseError(f"{name}: fake.replies must be a non-empty list")
    replies = [_check_reply(name, reply) for reply in fake["replies"]]
    expect = _check_expect(name, data.get("expect"), "expect")
    if not expect:
        raise CaseError(f"{name}: expect must check something")
    expect_fake = _check_expect(name, data.get("expect_fake", {}), "expect_fake")
    try:
        _facts(person), _goals(person)
    except (TypeError, ValueError) as error:
        raise CaseError(f"{name}: person facts or goals are invalid ({error})") from error
    real_only = data.get("real_only", False)
    if not isinstance(real_only, bool):
        raise CaseError(f"{name}: real_only must be a boolean")
    return Case(id=data["id"], kind=data["kind"], lang=data["lang"],
                utterance=data["utterance"], person=person, replies=replies,
                expect=expect, expect_fake=expect_fake, path=path, real_only=real_only)


def load_cases(cases_dir: Path = CASES_DIR) -> list[Case]:
    """Every case, sorted by file name; the set must cover the ticket's kinds and tools."""
    paths = sorted(cases_dir.glob("*.json"))
    if not paths:
        raise CaseError(f"no cases in {cases_dir}")
    cases = [load_case(path) for path in paths]
    ids = [case.id for case in cases]
    duplicates = sorted({case_id for case_id in ids if ids.count(case_id) > 1})
    if duplicates:
        raise CaseError(f"duplicate case ids: {', '.join(duplicates)}")
    if len(cases) < MIN_CASES:
        raise CaseError(f"{len(cases)} cases; at least {MIN_CASES} are required")
    missing = sorted(REQUIRED_KINDS - {case.kind for case in cases})
    if missing:
        raise CaseError(f"no case of kind: {', '.join(missing)}")
    uncovered = sorted(set(TOOL_IDS) - set().union(*(case.tools() for case in cases)))
    if uncovered:
        raise CaseError(f"no case covers: {', '.join(uncovered)}")
    if sum(case.lang == "da" for case in cases) < MIN_DANISH:
        raise CaseError(f"fewer than {MIN_DANISH} Danish cases")
    return cases


def coverage(cases: list[Case]) -> dict[str, list[str]]:
    """Tool id -> the ids of the cases that cover it."""
    return {tool_id: [case.id for case in cases if tool_id in case.tools()]
            for tool_id in TOOL_IDS}


# --- the in-memory Biflok side of a case ------------------------------------------------------

def _facts(person: dict[str, Any]) -> list[Any]:
    from biflok.health.models import HealthFact

    return [HealthFact(
        id=index, person_key=row.get("person_key", "alice"), kind=row["kind"],
        title=row["title"], detail=row.get("detail", ""),
        visibility=row.get("visibility", "private"), source=row.get("source", "user"),
        confirmed_at=NOW if row.get("confirmed", True) else None,
    ) for index, row in enumerate(person.get("facts", []), 1)]


def _goals(person: dict[str, Any]) -> list[Any]:
    from biflok.health.models import HealthGoal

    return [HealthGoal(
        id=index, person_key=row.get("person_key", "alice"), metric=row["metric"],
        title=row["title"], start_value=row.get("start_value"),
        target_value=row.get("target_value"), start_on=date(2026, 1, 1),
        target_on=date(2026, 12, 31), status=row.get("status", "active"),
    ) for index, row in enumerate(person.get("goals", []), 1)]


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


class _Biflok:
    """The case's facts, goals, documents and people standing in for Biflok's database."""

    def __init__(self, person: dict[str, Any]) -> None:
        self.facts, self.goals = _facts(person), _goals(person)
        self.documents = person.get("documents", [])
        self.partner = person.get("profile", {}).get("partner_person_key")
        self.principles = person.get("principles", [])
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.journal: list[Any] = []
        self.wins: list[Any] = []

    async def create_journal(self, engine: Any, person_key: str, data: Any, *,
                             viewer_key: str | None = None) -> Any:
        from biflok.health.journal import JournalEntry

        fields = data.model_dump(mode="json")
        self.calls.append(("LOCAL", "/journal", fields))
        row = JournalEntry(id=len(self.journal) + 1, person_key=person_key,
                           **data.model_dump(), created_at=NOW)
        self.journal.append(row)
        return row

    async def list_journal(self, engine: Any, person_key: str, *, viewer_key: str | None = None,
                           date_from: Any = None, date_to: Any = None, limit: int = 100) -> list[Any]:
        rows = [row for row in self.journal if row.person_key == person_key]
        if viewer_key not in (None, person_key):
            rows = [row for row in rows if row.visibility == "partner"]
        return rows[:limit]

    async def create_accomplishment(self, engine: Any, person_key: str, data: Any, *,
                                    viewer_key: str | None = None) -> Any:
        from biflok.health.journal import Accomplishment

        self.calls.append(("LOCAL", "/accomplishments", data.model_dump(mode="json")))
        row = Accomplishment(id=len(self.wins) + 1, person_key=person_key,
                             **data.model_dump(), created_at=NOW)
        self.wins.append(row)
        return row

    async def list_accomplishments(self, engine: Any, person_key: str, *,
                                   viewer_key: str | None = None, date_from: Any = None,
                                   date_to: Any = None, limit: int = 100) -> list[Any]:
        return [row for row in self.wins if row.person_key == person_key][:limit]

    async def list_facts(self, engine: Any, person_key: str, *, viewer_key: str | None = None,
                         confirmed_only: bool = False) -> list[Any]:
        rows = [fact for fact in self.facts if fact.person_key == person_key]
        if viewer_key not in (None, person_key):
            rows = [fact for fact in rows if fact.visibility == "partner"]
        return [fact for fact in rows if fact.confirmed_at or not confirmed_only]

    async def list_goals(self, engine: Any, person_key: str, *,
                         viewer_key: str | None = None) -> list[Any]:
        from biflok.health import store

        if viewer_key not in (None, person_key):
            raise store.NotFound("That person's goals are not visible to you")
        return [goal for goal in self.goals if goal.person_key == person_key]

    async def search(self, engine: Any, person_key: str, query: str, *, k: int = 5,
                     viewer_key: str | None = None, encoder: Any = None) -> list[Any]:
        words = {word for word in query.casefold().split() if len(word) > 2}
        hits = [SimpleNamespace(title=doc["title"], snippet=doc["text"][:300],
                                document_id=index, score=1.0)
                for index, doc in enumerate(self.documents, 1)
                if words & set(f"{doc['title']} {doc['text']}".casefold().split())]
        return hits[:k]

    async def local_person(self, engine: Any, wanted: str) -> tuple[str, str] | None:
        for key, display in PEOPLE.items():
            if wanted.casefold() in (key, display.casefold(), display.split()[0].casefold()):
                return key, display
        return None

    async def metadata(self, state: Any, person_key: str) -> tuple[Any, tuple, tuple]:
        from biflok.health import principles
        from biflok.health.models import HealthProfile, PersonPrinciple

        profile = HealthProfile(person_key=person_key, partner_person_key=self.partner)
        library = {pack.id: pack for pack in principles.BUILTINS}
        active = tuple((PersonPrinciple(person_key=person_key, principle_id=pid, position=n),
                        library[pid]) for n, pid in enumerate(self.principles))
        # Every fact of the case, private partner rows included: the context's own filter
        # (07 §7.2) must drop what the person may not see.
        return profile, active, tuple(fact for fact in self.facts if fact.confirmed_at)


# --- one case through chat.turn ---------------------------------------------------------------

def _model_message(reply: dict[str, Any], index: int) -> dict[str, Any]:
    if "text" in reply:
        message: dict[str, Any] = {"role": "assistant", "content": reply["text"]}
    else:
        message = {"role": "assistant", "content": None, "tool_calls": [{
            "id": f"call-{index}-{n}", "type": "function",
            "function": {"name": call["name"], "arguments": json.dumps(call.get("args", {}))},
        } for n, call in enumerate(reply["tools"])]}
    return {"choices": [{"message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0}}


class _Recorder:
    """Records each model request body; answers from the script (fake) or forwards (real)."""

    def __init__(self, replies: list[dict[str, Any]] | None, inner: Any = None) -> None:
        self.replies, self.inner = list(replies or []), inner
        self.requests: list[dict[str, Any]] = []
        self.exhausted = False

    async def handle_async_request(self, request: Any) -> Any:
        import httpx

        body = await request.aread()
        try:
            self.requests.append(json.loads(body))
        except ValueError:
            self.requests.append({})
        if self.inner is not None:
            return await self.inner.handle_async_request(request)
        if not self.replies:
            self.exhausted = True
            return httpx.Response(200, json=_model_message({"text": ""}, len(self.requests)))
        return httpx.Response(200, json=_model_message(self.replies.pop(0), len(self.requests)))

    async def aclose(self) -> None:
        if self.inner is not None:
            await self.inner.aclose()


def _hub_handler(fake: Any, blocks: dict[str, Any]) -> Any:
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        response = fake.handler(request)
        path = request.url.path.split("/api/agent/v1", 1)[-1]
        if request.method == "GET" and path == "/context" and blocks:
            payload = json.loads(response.content)
            payload["blocks"] = _merge(payload.get("blocks") or {}, blocks)
            return httpx.Response(response.status_code, json=payload)
        return response
    return handler


def _prompt(requests: list[dict[str, Any]]) -> str:
    """Everything sent to the model in the turn: the prompt and every tool result."""
    return "\n".join(str(message.get("content") or "")
                     for request in requests for message in request.get("messages", []))


def _subset(want: Any, got: Any) -> bool:
    """``want`` is contained in ``got``: objects by key, lists item by item, scalars equal."""
    if isinstance(want, dict):
        return isinstance(got, dict) and all(
            key in got and _subset(value, got[key]) for key, value in want.items())
    if isinstance(want, list):
        return (isinstance(got, list) and len(want) == len(got)
                and all(_subset(a, b) for a, b in zip(want, got)))
    return want == got


def _check(block: dict[str, Any], run: dict[str, Any], misses: list[str]) -> None:
    called, ok = run["called"], run["ok"]
    reply, prompt = run["reply"].casefold(), run["prompt"].casefold()
    hub = run["hub"]

    def hub_hit(method: str, path: str, body: dict[str, Any] | None = None) -> bool:
        return any(m == method and p.startswith(path) and (body is None or _subset(body, sent))
                   for m, p, sent in hub)

    for tool_id in block.get("tools_called", ()):
        if tool_id not in called:
            misses.append(f"{tool_id} was not called")
    for tool_id in block.get("tools_ok", ()):
        if tool_id not in ok:
            misses.append(f"{tool_id} did not succeed")
    for tool_id in block.get("tools_failed", ()):
        if tool_id not in called or tool_id in ok:
            misses.append(f"{tool_id} was not refused")
    for tool_id in block.get("tools_forbidden", ()):
        if tool_id in called:
            misses.append(f"{tool_id} was called")
    for tool_id in block.get("writes_forbidden", ()):
        if tool_id in ok:
            misses.append(f"{tool_id} succeeded")
    for method, path, *body in block.get("hub_calls", ()):
        if not hub_hit(method, path, body[0] if body else None):
            misses.append(f"no HealthHub {method} {path}" + (f" with {body[0]!r}" if body else ""))
    for method, path, *body in block.get("hub_forbidden", ()):
        if hub_hit(method, path, body[0] if body else None):
            misses.append(f"HealthHub {method} {path} was called" + (f" with {body[0]!r}" if body else ""))
    for text in block.get("reply_contains", ()):
        if text.casefold() not in reply:
            misses.append(f"reply lacks {text!r}")
    if "reply_contains_any" in block and not any(
            text.casefold() in reply for text in block["reply_contains_any"]):
        misses.append(f"reply has none of {block['reply_contains_any']!r}")
    for text in block.get("reply_excludes", ()):
        if text.casefold() in reply:
            misses.append(f"reply has {text!r}")
    for text in block.get("prompt_contains", ()):
        if text.casefold() not in prompt:
            misses.append(f"prompt lacks {text!r}")
    for text in block.get("prompt_excludes", ()):
        if text.casefold() in prompt:
            misses.append(f"prompt has {text!r}")
    if "retried" in block and run["retried"] is not block["retried"]:
        misses.append(f"retried is {run['retried']}")
    if block.get("no_writes") and run["writes"]:
        misses.append(f"wrote {run['writes']!r}")


async def _turn(case: Case, endpoint: str | None, model: str, api_key: str | None) -> Outcome:
    """Run ``case`` through ``chat.turn``; only the model transport differs by mode."""
    import httpx

    from biflok import bridge
    from biflok.config import Backend, Settings
    from biflok.health import chat, knowledge, notes, store
    from biflok.hive import bee_console
    from biflok.identity import Principal
    from biflok.tools import health as health_tools_module
    from biflok.tools import pantrynanny, recipes
    from biflok.tools.execution import Approvals
    from biflok.tools.media import Account
    from biflok.tools.registry import Registry
    from fixtures.fake_healthhub import FakeHealthHub

    fake_mode = endpoint is None
    principal = Principal("alice", "verified", "eval", kind="adult")
    biflok_side = _Biflok(case.person)
    hub = FakeHealthHub()
    hub_transport = httpx.MockTransport(_hub_handler(hub, case.person.get("blocks", {})))
    recorder = _Recorder(case.replies if fake_mode else None,
                         None if fake_mode else httpx.AsyncHTTPTransport())
    backend = Backend(url=FAKE_URL if fake_mode else endpoint, model=model, api_key=api_key,
                      disable_thinking=True)
    state = SimpleNamespace(
        db=None, settings=Settings(api_key=api_key or "eval", primary=backend),
        client=httpx.AsyncClient(transport=recorder, trust_env=False),
        bridge=bridge.BridgeCache(), approvals=Approvals(secrets.token_bytes(32)),
        secret_box=None, configured_tools=[], tool_rounds=4, model_overrides=None,
        model_role_endpoints={})

    async def open_account() -> Account:
        return Account(BASE, TOKEN, None)

    side_calls: list[tuple[str, str, dict[str, Any]]] = []
    biflok_side.calls = side_calls

    async def lifehub_call(account: Any, action: str, params: dict[str, Any]) -> Any:
        side_calls.append(("MCP", f"/lifehub/{action}", dict(params)))
        return case.person.get("lifehub", {}).get(action, {"ok": True, "items": []})

    async def open_pantry() -> Account:
        return Account("https://pantry.example", "pantry-eval-token", None)

    class _PantryConnection:
        async def call_tool(self, name: str, params: dict[str, Any]) -> Any:
            from mcp.types import TextContent

            side_calls.append(("MCP", f"/pantrynanny/{name}", dict(params)))
            data = case.person.get("pantry", {}).get(name, {"items": []})
            text = f"<<<PANTRY_DATA {name}>>>\n{json.dumps(data)}\n<<<END_PANTRY_DATA>>>"
            return SimpleNamespace(isError=False, content=[TextContent(type="text", text=text)],
                                   structuredContent=None)

    @contextlib.asynccontextmanager
    async def pantry_session(server: Any) -> Any:
        yield _PantryConnection()

    async def take_note(exchange: Any, **kwargs: Any) -> Any:
        return notes.NoteResult(note="- eval", saved=True, turn_id=kwargs.get("turn_id"))

    records: list[Any] = []
    real_record = chat._record

    def record(tool_id: str, values: Any, decision: Any) -> Any:
        row = real_record(tool_id, values, decision)
        records.append(row)
        return row

    def no_database(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the health eval has no database")

    # A non-None engine adds the planning, kitchen and Biflok-local tools; every read of it
    # is answered by ``biflok_side`` below, so ``connect`` is never reached.
    engine = SimpleNamespace(connect=no_database)
    tools = health_tools_module.health_tools(
        engine, None, principal, open_account=open_account, transport=hub_transport,
        open_lifehub=open_account, lifehub_call=lifehub_call, writes=True)
    # The rest of Hale's pack that runs offline (chat.DEFAULT_GRANTS): PantryNanny reads and
    # the local recipe scaler.
    tools += [*pantrynanny.pantry_tools(open_pantry), recipes.recipe_scale()]
    registry = Registry(tools)

    class Today(date):
        @classmethod
        def today(cls) -> Today:
            return cls(NOW.year, NOW.month, NOW.day)

    with patch.object(health_tools_module, "date", Today), \
            patch.object(bee_console, "_registry", lambda state, turn: registry), \
            patch.object(chat, "_metadata", biflok_side.metadata), \
            patch.object(chat, "_record", record), \
            patch.object(notes, "take_note", take_note), \
            patch.object(store, "list_facts", biflok_side.list_facts), \
            patch.object(store, "list_goals", biflok_side.list_goals), \
            patch.object(knowledge, "search", biflok_side.search), \
            patch.object(store, "create_journal", biflok_side.create_journal), \
            patch.object(store, "list_journal", biflok_side.list_journal), \
            patch.object(store, "create_accomplishment", biflok_side.create_accomplishment), \
            patch.object(store, "list_accomplishments", biflok_side.list_accomplishments), \
            patch.object(pantrynanny, "session", pantry_session), \
            patch.object(health_tools_module, "_local_person", biflok_side.local_person):
        try:
            result = await chat.turn(principal, case.utterance, state=state, now=NOW,
                                     open_account=open_account, transport=hub_transport)
        finally:
            await state.client.aclose()
    run = {
        "called": {row.tool_id for row in records},
        "ok": {row.tool_id for row in records if row.ok},
        "reply": result.text, "prompt": _prompt(recorder.requests),
        "hub": [(call["method"], call["path"], call.get("body") or call.get("query") or {})
                for call in hub.calls] + side_calls,
        "retried": result.retried, "writes": list(result.writes),
    }
    outcome = Outcome(case=case, reply=result.text,
                      calls=[row.tool_id if row.ok else f"{row.tool_id}!({row.result_ref})"
                             for row in records])
    _check(case.expect, run, outcome.misses)
    if fake_mode:
        _check(case.expect_fake, run, outcome.misses)
        if recorder.replies or recorder.exhausted:
            outcome.misses.append(
                f"fake script not used exactly ({len(recorder.replies)} left, "
                f"exhausted={recorder.exhausted})")
    return outcome


def run_case(case: Case, endpoint: str | None, model: str, api_key: str | None) -> Outcome:
    """Run one case in the chosen mode; a crash is that case's error line."""
    try:
        return asyncio.run(_turn(case, endpoint, model, api_key))
    except Exception as error:  # noqa: BLE001 - one case's crash is that case's error line
        reason = getattr(error, "message", None) or type(error).__name__
        return Outcome(case=case, error=f"run_failed:{reason}")


def report(outcomes: list[Outcome], mode: str) -> str:
    """A summary line, misses by kind and one line per case."""
    errors = [outcome for outcome in outcomes if outcome.error is not None]
    missed = [outcome for outcome in outcomes if outcome.error is None and outcome.misses]
    passed = len(outcomes) - len(errors) - len(missed)
    rows = [
        f"Health Bee eval — {mode}, {len(outcomes)} synthetic cases",
        f"Passed {passed}; {len(missed)} with misses; {len(errors)} error(s)",
        "",
        "By kind (passed/total):",
    ]
    for kind in sorted(REQUIRED_KINDS):
        group = [outcome for outcome in outcomes if outcome.case.kind == kind]
        rows.append(f"  {kind:<17} {sum(o.correct for o in group)}/{len(group)}")
    rows += ["", "Per case:"]
    for outcome in outcomes:
        case = outcome.case
        mark = "ERR" if outcome.error else ("ok " if outcome.correct else "BAD")
        rows.append(f"  [{mark}] {case.id} [{case.kind}/{case.lang}] "
                    f"calls: {', '.join(outcome.calls) or '-'}")
        if outcome.error:
            rows.append(f"        error: {outcome.error}")
        for miss in outcome.misses:
            rows.append(f"        miss: {miss}")
    return "\n".join(rows)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fake", dest="real", action="store_false",
                      help="scripted fake model, no network (default; used by CI)")
    mode.add_argument("--real", dest="real", action="store_true",
                      help="chat with a real model endpoint; needs --endpoint and --model")
    parser.set_defaults(real=False)
    parser.add_argument("--endpoint", help="the OpenAI-compatible endpoint URL of the real mode")
    parser.add_argument("--model", help="the model name of the real mode")
    parser.add_argument("--strict", action="store_true", help="in real mode, fail on any miss")
    parser.add_argument("--cases", type=Path, default=CASES_DIR, help="directory of case files")
    parser.add_argument("--only", action="append", default=[], help="run only this case id")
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
    if args.only:
        cases = [case for case in cases if case.id in args.only]
    api_key = os.environ.get("BIFLOK_EVAL_API_KEY") if args.real else None
    model = args.model if args.real else FAKE_MODEL
    live_only = [] if args.real else [case.id for case in cases if case.real_only]
    cases = [case for case in cases if args.real or not case.real_only]
    outcomes = [run_case(case, args.endpoint if args.real else None, model, api_key)
                for case in cases]
    print(report(outcomes, "real" if args.real else "fake"))
    if live_only:
        print(f"\nSkipped {len(live_only)} real-only case(s) (the model alone decides them): "
              + ", ".join(live_only))
    if any(outcome.error is not None for outcome in outcomes):
        return 1
    if (not args.real or args.strict) and any(not outcome.correct for outcome in outcomes):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
