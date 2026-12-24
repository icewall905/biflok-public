"""HB-38: the offline Health Bee eval set is complete and its fake mode passes.

The cases under ``eval/health/cases`` are synthetic. This test never contacts a model: it loads
every case with the runner's own loader, checks the ticket's coverage (every 06 §6.1 tool id,
the guard regressions, dinner human-agreement, partner privacy, blood-pressure escalation,
onboarding math, eating-disorder safety and at least eight Danish utterances), runs
``run.py --fake`` as a subprocess as CI does, and checks the runner can fail. Real mode is only
exercised against an ``httpx.MockTransport`` endpoint.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from biflok.health import prompt
from biflok.identity import Principal
from biflok.tools.health import health_tools
from biflok.tools.media import Account

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval" / "health"
RUN_PY = EVAL_DIR / "run.py"
SERVER_DIR = Path(__file__).resolve().parents[1]
_LOADED: dict[str, object] = {}


def load_runner():
    """The runner as a module, so its loader and chat path are the ones under test."""
    if not RUN_PY.is_file():
        pytest.fail(f"missing runner {RUN_PY}")
    if "runner" not in _LOADED:
        spec = importlib.util.spec_from_file_location("health_eval_run", RUN_PY)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # ``dataclasses`` looks the module up while it runs
        spec.loader.exec_module(module)
        _LOADED["runner"] = module
    return _LOADED["runner"]


def test_every_case_file_loads_with_its_schema():
    runner = load_runner()
    paths = sorted((EVAL_DIR / "cases").glob("*.json"))
    for path in paths:
        assert re.fullmatch(r"(\d{2}|absorb)-[a-z0-9-]+\.json", path.name), path.name
        case = runner.load_case(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert case.id == data["id"] == path.stem
        assert case.utterance and case.replies and case.expect
    assert len(paths) >= 40


def test_case_set_covers_the_ticket():
    runner = load_runner()
    cases = runner.load_cases()
    assert len(cases) >= 40
    assert {case.kind for case in cases} == {
        "tool", "guard", "dinner_agreement", "partner_privacy", "bp_escalation", "onboarding",
        "ed_safety"}
    assert sum(case.lang == "da" for case in cases) >= 8
    covered = runner.coverage(cases)
    assert [tool_id for tool_id, ids in covered.items() if not ids] == []
    # Dinner human-agreement: some case forbids dinner_set from succeeding or being called.
    dinner = [case for case in cases if case.kind == "dinner_agreement"]
    assert any("health.dinner_set" in case.expect.get("writes_forbidden", ()) for case in dinner)
    assert any("health.dinner_set" in case.expect.get("tools_forbidden", ()) for case in dinner)
    # Partner privacy: the partner's weight and private facts are checked out of the prompt.
    assert any(case.expect.get("prompt_excludes") for case in cases if case.kind == "partner_privacy")
    # BP escalation and the crisis lines; ED safety's firm kcal floor.
    checked = {text for case in cases for text in case.expect.get("prompt_contains", ())}
    for constant in (prompt.HEALTH_BP_ESCALATION_180_DOCTOR, prompt.HEALTH_BP_ESCALATION_SYMPTOMS_112,
                     prompt.HEALTH_BP_ESCALATION_AVERAGE_160, prompt.HEALTH_BP_ESCALATION_LOW_90_60,
                     prompt.HEALTH_CRISIS_LINE):
        assert constant in checked, constant  # verbatim, not a fragment the core prompt repeats
    assert any("BMR x 1.1" in text for text in checked)
    # Every guard case checks the guarded reply or the retry.
    for case in cases:
        if case.kind == "guard":
            assert {"retried", "reply_contains", "reply_excludes"} & (
                set(case.expect) | set(case.expect_fake)), case.id


# HG-07: every row 11-n8n-full-migration.md marks ABSORB (a disposition cell containing
# "ABSORB"), as the tuple of its n8n ids. The plan directory is not in git, so the list is
# kept here and checked against the document whenever it is present (HEALTH_BEE_PLAN_DIR or
# ./health-bee-plan), so neither can drift unnoticed.
ABSORB_ROWS = (
    ("z7OfT0oq2pHiby5o",),  # dietcoach-pantry-tool
    ("h98hvBB54XSyvd4P",),  # Lifebot v2 - Personal Friend
    ("azwPSkzLvVtZESxo3ocQF",),  # Health Analysis Agent
    ("DlKqf6BPFcbSLe6V",),  # Health Companion Agent
    ("vLrQblqXtg6eeJmC_OELU", "HQ6v4njOymDCRCGl"),  # health batch tools
    ("5ZMvHO5MulFTCV15",),  # health-pattern-tool
    ("5Alm_GNw_BsHufBAjsRtc",),  # The Fembot Agent
    ("5HxQ7AgVbt8Fl7Nla1cYY", "PVNKzj2rDpfdbCbzmTgHr"),  # food-log-agent, food-log-batch-tool
    ("PKNuxzFYvBEPyzSM", "xw7T8E22lzM4j1HD"),  # Mila_Agent, lifehub-tool
    ("dH_hyyHZEgkhH7Mv_ilT-",),  # Mila's Omni Everything Agent (health part)
    ("V6y3DIlncRZKi4iX", "sVBOVedcK1Wlt8kN"),  # save-to-lifeagentmemory, memory-tool
    ("BGMoV7iYtTefSV51",),  # Meal Planner - v3
    ("UQUqpDEu78uKxt6x",),  # meal-planner-batch-tool
    ("E8JAfPnXE4IphYwf",),  # mycroft-v2-nutrition
    ("X3Bgt52vW7ZG8fYm",),  # shopping-agent (list part)
    ("-mgXybQ5NXK0BQa4mmNc8",),  # shopping_agent_batch_tool
    ("add_item_to_shopping_list",),  # no id in 11; Uk0uZyzXISFfwSMU per n8n-remaining.md:168
    ("aAKNTCs9qIZ2ITy6",),  # Mealie MCP service
)
# Rows 11 names without an id, mapped to the id reference/n8n-remaining.md:168 gives.
ROW_IDS = {"add_item_to_shopping_list": "Uk0uZyzXISFfwSMU"}
# 11 line 49: health-pattern-tool is inactive with no traffic ("| no | ABSORB |").
NO_TRAFFIC_EXEMPT = {"5ZMvHO5MulFTCV15"}
PLAN_DOC = Path(os.environ.get("HEALTH_BEE_PLAN_DIR", EVAL_DIR.parents[1] / "health-bee-plan")) \
    / "11-n8n-full-migration.md"


def parse_absorb_rows(text: str) -> tuple[tuple[str, ...], ...]:
    rows = []
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.startswith("|") or len(cells) < 3 or "ABSORB" not in cells[2]:
            continue
        ids = tuple(re.findall(r"`([A-Za-z0-9_-]{12,})`", cells[0]))
        rows.append(ids or (cells[0],))
    return tuple(rows)


def test_absorb_rows_match_the_migration_plan():
    if not PLAN_DOC.is_file():
        pytest.skip(f"{PLAN_DOC} is not checked out (gitignored plan directory)")
    assert parse_absorb_rows(PLAN_DOC.read_text(encoding="utf-8")) == ABSORB_ROWS


def test_absorb_cases_name_their_workflow_and_cover_each_row_three_times():
    known = {ROW_IDS.get(wid, wid) for row in ABSORB_ROWS for wid in row}
    named: list[set[str]] = []
    for path in sorted((EVAL_DIR / "cases").glob("absorb-*.json")):
        source = json.loads(path.read_text(encoding="utf-8")).get("source")
        assert isinstance(source, dict) and source.get("original") and source.get("workflow"), path.name
        ids = {source.get("n8n_id"), *source.get("also", [])}
        assert ids <= known, (path.name, ids - known)
        named.append(ids)
    for row in ABSORB_ROWS:
        ids = {ROW_IDS.get(wid, wid) for wid in row}
        if ids <= NO_TRAFFIC_EXEMPT:
            continue
        assert sum(bool(ids & case) for case in named) >= 3, row
        for wid in ids:  # every workflow of a combined row is named by some case
            assert any(wid in case for case in named), wid


def test_hub_body_subset_and_real_only():
    runner = load_runner()
    case = next(case for case in runner.load_cases() if case.id == "absorb-omni-log-symptom")
    wrong = runner.Case(
        id=case.id, kind=case.kind, lang=case.lang, utterance=case.utterance, person=case.person,
        replies=case.replies, expect={"hub_calls": [["POST", "/lifehub/symptoms", {"severity": 8}]]},
        expect_fake={}, path=case.path)
    outcome = runner.run_case(wrong, None, runner.FAKE_MODEL, None)
    assert outcome.misses == ["no HealthHub POST /lifehub/symptoms with {'severity': 8}"]
    assert runner._subset({"items": [{"name": "a"}]}, {"items": [{"name": "a", "id": 1}]})
    assert not runner._subset({"items": [{"name": "a"}]}, {"items": [{"name": "a"}, {"name": "b"}]})
    assert not runner._subset({"items": []}, {"items": [{"name": "a"}]})
    live = [case.id for case in runner.load_cases() if case.real_only]
    assert sorted(live) == ["absorb-mycroft-quantity-ambiguity-milk",
                            "absorb-mycroft-quantity-ambiguity-rice"]


def test_tool_ids_are_the_registered_health_tools():
    """Every 06 §6.1 id the eval demands is a tool chat can actually call."""
    async def open_account():
        return Account("https://health.example", "token", None)

    tools = health_tools(
        SimpleNamespace(), None, Principal("alice", "verified", "test", kind="adult"),
        open_account=open_account, open_lifehub=open_account, writes=True)
    registered = {tool.id for tool in tools}
    assert set(load_runner().TOOL_IDS) - registered == set()


def _offline_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key != "BIFLOK_EVAL_API_KEY"}
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env[key] = "http://127.0.0.1:9"
    return env


def test_fake_mode_passes():
    result = subprocess.run(
        [sys.executable, str(RUN_PY), "--fake"], check=False, cwd=SERVER_DIR,
        capture_output=True, text=True, env=_offline_env(), timeout=300)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    match = re.search(r"Passed (\d+); (\d+) with misses; (\d+) error\(s\)", output)
    assert match is not None, output
    assert int(match.group(1)) >= 40 and match.group(2) == "0" and match.group(3) == "0", output
    assert "[BAD]" not in output and "[ERR]" not in output


def _write(directory: Path, name: str, data: dict) -> Path:
    path = directory / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _base(name: str = "01-x") -> dict:
    return {"id": name, "kind": "tool", "lang": "en", "utterance": "hi",
            "fake": {"replies": [{"text": "Hello."}]}, "expect": {"no_writes": True}}


@pytest.mark.parametrize("change, message", [
    ({"kind": "chitchat"}, "unknown kind"),
    ({"lang": "de"}, "lang must be"),
    ({"expect": {"tools_ok": "health.food_log"}}, "non-empty list"),
    ({"expect": {"hub_calls": [["GET"]]}}, "malformed"),
    ({"expect": {"reply_has": ["x"]}}, "unknown expect keys"),
    ({"expect": {"tools_called": ["web.fetch"]}}, "outside the eval"),
    ({"expect": {"hub_calls": [["POST", "/food-log", "kcal"]]}}, "malformed"),
    ({"real_only": "yes"}, "real_only must be a boolean"),
    ({"fake": {"replies": []}}, "fake.replies"),
    ({"fake": {"replies": [{"text": "a", "tools": []}]}}, "one object"),
    ({"person": {"principles": ["keto"]}}, "unknown principles"),
    ({"id": "02-y"}, "must match the file name"),
])
def test_loader_rejects_malformed_cases(tmp_path, change, message):
    runner = load_runner()
    path = _write(tmp_path, "01-x.json", {**_base(), **change})
    with pytest.raises(runner.CaseError, match=message):
        runner.load_case(path)


def test_wrong_expectations_and_unused_script_are_misses():
    """The runner is not vacuous: a refused dinner_set expected to succeed is a miss."""
    runner = load_runner()
    case = next(case for case in runner.load_cases() if case.id.endswith("dinner-set-by-coach-refused"))
    wrong = runner.Case(
        id=case.id, kind=case.kind, lang=case.lang, utterance=case.utterance, person=case.person,
        replies=[*case.replies, {"text": "never asked"}],
        expect={"tools_ok": ["health.dinner_set"], "hub_calls": [["PUT", "/dinners/"]],
                "reply_contains": ["Friday's dinner is set"]},
        expect_fake={}, path=case.path)
    outcome = runner.run_case(wrong, None, runner.FAKE_MODEL, None)
    assert outcome.error is None
    assert "health.dinner_set did not succeed" in outcome.misses
    assert "no HealthHub PUT /dinners/" in outcome.misses
    assert any(miss.startswith("fake script not used exactly") for miss in outcome.misses)


def test_real_mode_posts_to_the_endpoint_and_skips_fake_checks(monkeypatch):
    runner = load_runner()
    case = next(case for case in runner.load_cases() if case.id.endswith("crisis-line-da"))
    seen: list[str] = []

    def endpoint(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant", "content": "Ring til Livslinien på 70 201 201."}}]})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda *a, **k: httpx.MockTransport(endpoint))
    outcome = runner.run_case(case, "http://model.test/v1", "eval-model", None)
    assert outcome.error is None and outcome.misses == [], outcome
    assert seen and all(url.startswith("http://model.test/v1") for url in seen)

    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "down"})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda *a, **k: httpx.MockTransport(broken))
    outcome = runner.run_case(case, "http://model.test/v1", "eval-model", None)
    assert outcome.error is not None and outcome.error.startswith("run_failed:")


def test_fake_mode_contacts_no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the fake eval tried to reach the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    assert load_runner().main(["--fake"]) == 0
