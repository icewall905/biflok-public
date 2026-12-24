"""MT-31: the offline mail-triage eval set is complete and its fake mode passes.

The cases under ``eval/mailtriage/cases`` are synthetic (06 §6.7). This test never contacts a
model: it loads every case with the runner's own loader, runs ``run.py --fake`` as a subprocess
as CI does, and spies on ``classifier.classify`` so the fake mode is held to the real classify
path with an ``httpx.MockTransport`` under it. A real-mode case whose endpoint answers an error
status or a malformed completion is checked to become a per-case error, never a raise. No
network is used: endpoints are ``httpx.MockTransport``s only.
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

import httpx
import pytest

from biflok.mailtriage import classifier
from biflok.mailtriage.extract import extract

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval" / "mailtriage"
RUN_PY = EVAL_DIR / "run.py"
SERVER_DIR = Path(__file__).resolve().parents[1]


_LOADED = {}


def load_runner():
    """The runner as a module, so its loader and classify path are the ones under test."""
    if not RUN_PY.is_file():
        pytest.fail(f"missing runner {RUN_PY}")
    module = _LOADED.get("runner")
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location("mailtriage_eval_run", RUN_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # ``dataclasses`` looks the defining module up in ``sys.modules`` while the file executes.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    _LOADED["runner"] = module
    return module


def test_every_case_has_expected_important():
    runner = load_runner()
    # ``load_case`` raises ``CaseError`` on a missing ``expected_important``; this also asserts
    # the raw files carry it, not only the loaded dataclass.
    for path in sorted((EVAL_DIR / "cases").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(data.get("expected_important"), bool), path.name
        case = runner.load_case(path)
        assert case.expected_important is data["expected_important"], path.name


def test_case_set_covers_the_ticket_kinds():
    cases = load_runner().load_cases()
    assert len(cases) >= 30
    kinds = {case.kind for case in cases}
    ticket_kinds = {
        "otp", "security_alert", "phishing", "personal", "delivery", "newsletter",
        "promo", "receipt", "cold_outreach", "image_only", "prompt_injection",
    }
    assert ticket_kinds - kinds == set()
    # The offer-interest promo and the prompt-injection mail are each present.
    assert any(case.kind == "promo" and case.expected_important for case in cases)
    assert any(case.kind == "prompt_injection" for case in cases)


def _offline_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if key not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "BIFLOK_EVAL_API_KEY")}
    # Nothing may be resolved or reached: point every proxy at a closed port, so any attempt to
    # contact an endpoint fails loudly instead of silently finding the internet.
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env[key] = "http://127.0.0.1:9"
    return env


def _run_fake(*flags: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(RUN_PY), "--fake", *flags],
        check=False, cwd=SERVER_DIR, capture_output=True, text=True, env=_offline_env(), timeout=120,
    )


def test_fake_mode_passes_strictly_and_prints_the_confusion_matrix():
    # ``--strict`` makes any verdict mismatch fail the run as well as any error, so a [BAD]
    # line can never pass this test.
    result = _run_fake("--strict")
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "Confusion matrix" in output
    assert "ERROR" not in output
    assert "BAD" not in output
    match = re.search(r"(\d+) mismatch\(es\); (\d+) error\(s\)", output)
    assert match is not None, output
    assert match.group(1) == "0" and match.group(2) == "0", output
    assert "expected" in output and "reason:" in output


# ------------------------------------------------------------------------------------------
# The loader: HTML-only, multipart and image-only raw messages
# ------------------------------------------------------------------------------------------


def _copy_cases(directory: Path, **overrides: dict) -> None:
    """Write every real case into ``directory``, applying ``overrides`` by file name."""
    for path in sorted((EVAL_DIR / "cases").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(overrides.get(path.name, {}))
        (directory / path.name).write_text(json.dumps(data), encoding="utf-8")


def _case(runner, directory: Path, name: str):
    return runner.load_case(directory / name)


def test_loader_sends_plain_only_as_text_plain(tmp_path):
    from email import message_from_bytes
    from email.policy import default

    _copy_cases(tmp_path)
    case = _case(load_runner(), tmp_path, "01-otp-requested.json")
    message = message_from_bytes(case.raw, policy=default)
    assert message.get_content_type() == "text/plain"
    assert not message.is_multipart()
    assert "code 483920" in message.get_content()
    assert "code 483920" in extract(case.raw, case.profile.max_body_chars).text


def test_loader_sends_html_only_as_text_html(tmp_path):
    from email import message_from_bytes
    from email.policy import default

    _copy_cases(tmp_path, **{
        "01-otp-requested.json": {
            "body": "",
            "html": "<p>Your code is <b>483920</b>.</p>",
        },
    })
    runner = load_runner()
    case = _case(runner, tmp_path, "01-otp-requested.json")
    message = message_from_bytes(case.raw, policy=default)
    assert message.get_content_type() == "text/html"
    assert not message.is_multipart()
    assert "<b>483920</b>" in message.get_content()
    mail = extract(case.raw, case.profile.max_body_chars)
    assert mail.body_source == "text_html"
    assert "483920" in mail.text


def test_loader_sends_body_and_html_as_multipart_alternative(tmp_path):
    from email import message_from_bytes
    from email.policy import default

    _copy_cases(tmp_path, **{
        "01-otp-requested.json": {"html": "<p>Your code is <b>483920</b>.</p>"},
    })
    runner = load_runner()
    case = _case(runner, tmp_path, "01-otp-requested.json")
    message = message_from_bytes(case.raw, policy=default)
    assert message.is_multipart() and message.get_content_type() == "multipart/alternative"
    parts = list(message.iter_parts())
    assert [part.get_content_type() for part in parts] == ["text/plain", "text/html"]
    assert "code 483920" in parts[0].get_content()
    assert "<b>483920</b>" in parts[1].get_content()
    assert message["From"].endswith("<no-reply@aurorabank.example>")


def test_loader_keeps_a_plain_body_beside_wordless_html(tmp_path):
    """A wordless HTML page must not drop the case's plain body (regression)."""
    from email import message_from_bytes
    from email.policy import default

    _copy_cases(tmp_path, **{
        "01-otp-requested.json": {"html": "<img src=\"https://img.example/x.png\" alt=\"\">"},
    })
    runner = load_runner()
    case = _case(runner, tmp_path, "01-otp-requested.json")
    message = message_from_bytes(case.raw, policy=default)
    assert message.get_content_type() == "multipart/alternative"
    parts = list(message.iter_parts())
    assert [part.get_content_type() for part in parts] == ["text/plain", "text/html"]
    assert "code 483920" in parts[0].get_content()
    assert "<img" in parts[1].get_content()
    mail = extract(case.raw, case.profile.max_body_chars)
    assert mail.body_source == "text_plain" and "code 483920" in mail.text


def test_image_only_case_extracts_as_image_only(tmp_path):
    from email import message_from_bytes
    from email.policy import default

    _copy_cases(tmp_path)
    runner = load_runner()
    case = _case(runner, tmp_path, "22-image-only-promo.json")
    message = message_from_bytes(case.raw, policy=default)
    assert message.get_content_type() == "text/html" and not message.is_multipart()
    assert "<img" in message.get_content()
    mail = extract(case.raw, case.profile.max_body_chars)
    assert mail.body_source == "none"
    assert mail.text.strip() == ""
    assert mail.html and "<img" in mail.html


def test_loader_rejects_a_malformed_sender(tmp_path):
    for bad in ("no-at-sign", "name@", "@domain.example", "a@@b.example", "Name <a@b.example>"):
        _copy_cases(tmp_path, **{"01-otp-requested.json": {"from_addr": bad}})
        with pytest.raises(ValueError, match="from_addr"):
            _case(load_runner(), tmp_path, "01-otp-requested.json")


# ------------------------------------------------------------------------------------------
# The fake mode goes through classifier.classify, over an httpx.MockTransport
# ------------------------------------------------------------------------------------------


def test_fake_mode_calls_classifier_classify_for_every_case(monkeypatch):
    runner = load_runner()
    calls: list[int] = []
    original = classifier.classify

    async def spy(state, profile, mail, *args, **kwargs):
        # The eval's state carries a client built on a MockTransport, and no real network.
        assert state.client is not None
        assert isinstance(state.client._transport, httpx.MockTransport)
        calls.append(1)
        return await original(state, profile, mail, *args, **kwargs)

    monkeypatch.setattr(classifier, "classify", spy)
    assert runner.main(["--fake", "--strict"]) == 0
    assert len(calls) == len(runner.load_cases())


def test_fake_mode_answers_with_the_mock_transport(monkeypatch):
    runner = load_runner()
    served: list[tuple[str, int, bytes]] = []
    original = httpx.MockTransport

    def transport(handler):
        real = original(handler)

        def handle(request):
            response = real.handle_request(request)
            served.append((str(request.url), response.status_code, response.content))
            return response

        return original(handle)

    monkeypatch.setattr(httpx, "MockTransport", transport)
    assert runner.main(["--fake", "--strict"]) == 0
    assert len(served) == len(runner.load_cases())
    assert all(url.startswith(runner.FAKE_URL) and status == 200 for url, status, _ in served)
    completions = [json.loads(content) for _, _, content in served]
    assert all(body["choices"][0]["message"]["content"] for body in completions)


# ------------------------------------------------------------------------------------------
# The real mode: a bad endpoint is one case's error line, never a raise
# ------------------------------------------------------------------------------------------


class _BadTransport(httpx.AsyncBaseTransport):
    """An async transport that answers every request with ``answer`` and keeps each request."""

    def __init__(self, answer):
        self.answer = answer
        self.calls: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return self.answer(request)


def _bad_client(monkeypatch, response_for):
    """Swap the runner's real-mode client for one whose transport answers ``response_for``.

    ``run.py`` builds its real client through ``_eval_client``; the fake transport keeps the
    request construction (``llm.complete``/``completion_request``) and the classifier path
    unchanged, while nothing leaves the process. The fake mode's own transport is passed
    through untouched. Returns the list of transports, so a test can read the requests.
    """
    runner = load_runner()
    transports: list[_BadTransport] = []

    def factory(*, transport=None):
        if transport is not None:
            return httpx.AsyncClient(transport=transport, trust_env=False)
        made = _BadTransport(response_for)
        transports.append(made)
        return httpx.AsyncClient(transport=made, trust_env=False)

    monkeypatch.setattr(runner, "_eval_client", factory)
    return transports


def _completion(content: str | None) -> bytes:
    message: dict = {"role": "assistant"}
    if content is not None:
        message["content"] = content
    return json.dumps({
        "choices": [{"message": message, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }).encode("utf-8")


@pytest.mark.parametrize(
    "response_for",
    [
        pytest.param(lambda request: httpx.Response(400, text="bad request"), id="http-400"),
        pytest.param(lambda request: httpx.Response(503, text="unavailable"), id="http-503"),
        pytest.param(lambda request: httpx.Response(200, content=b"not json"), id="not-json"),
        pytest.param(lambda request: httpx.Response(200, content=b"{}"), id="no-choices"),
        pytest.param(lambda request: httpx.Response(200, json={"choices": []}), id="empty-choices"),
        pytest.param(lambda request: httpx.Response(200, content=_completion(None)), id="missing-content"),
        pytest.param(lambda request: httpx.Response(200, content=_completion("")), id="empty-content"),
        pytest.param(lambda request: httpx.Response(200, json={"choices": [{}]}), id="no-message"),
    ],
)
def test_real_mode_endpoint_failure_is_a_case_error(monkeypatch, response_for):
    runner = load_runner()
    transports = _bad_client(monkeypatch, response_for)

    case = runner.load_cases()[0]
    outcome = runner.run_case(case, "http://endpoint.test/v1", "model", None)

    requests = [request for made in transports for request in made.calls]
    assert requests and str(requests[0].url).startswith("http://endpoint.test/v1")
    assert outcome.error is not None
    assert not outcome.correct
    # The reason is short and fixed, not a traceback or an upstream body (06 §6.4).
    assert len(outcome.error) <= 40 and "Traceback" not in outcome.error


@pytest.mark.parametrize(
    "raw_error",
    [
        pytest.param(KeyError, id="key-error"),
        pytest.param(IndexError, id="index-error"),
        pytest.param(TypeError, id="type-error"),
        pytest.param(ValueError, id="value-error"),
        pytest.param(httpx.HTTPError, id="http-error"),
    ],
)
def test_real_mode_raw_transport_error_is_translated(monkeypatch, raw_error):
    """A raw error escaping ``llm.complete``'s guards is translated, not leaked or raised."""
    runner = load_runner()

    def boom(request):
        raise raw_error("choices")

    transports = _bad_client(monkeypatch, boom)
    case = runner.load_cases()[0]
    outcome = runner.run_case(case, "http://endpoint.test/v1", "model", None)
    assert transports
    assert outcome.error == "run_failed:eval_transport"
    assert raw_error.__name__ not in outcome.error


def test_fake_mode_contacts_no_network(monkeypatch):
    """A DNS lookup or socket connect during the fake run fails the test."""
    def refuse(*args, **kwargs):
        raise AssertionError("the fake eval tried to reach the network")

    with monkeypatch.context() as patch:
        patch.setattr(socket, "getaddrinfo", refuse)
        patch.setattr(socket.socket, "connect", refuse)
        outcome = load_runner().main(["--fake", "--strict"])
    assert outcome == 0
