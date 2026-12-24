"""MT-11: the classifier's role chain, schema, safeguards and empty message.

Every model call is an ``httpx.MockTransport``: no endpoint is contacted. The prompt registry
is not loaded (``state.db`` is ``None``), so the code defaults are the prompts. Usage telemetry
buffers calls in memory; the tests read them and clear them, no database is needed.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet

from biflok import llm, model_settings, usage
from biflok.config import Backend, Settings
from biflok.hive import prompts
from biflok.mailtriage import classifier
from biflok.mailtriage.models import ExtractedMail, Profile
from biflok.settings_store import SecretBox

PRIMARY_URL = "http://primary.test/v1"
FALLBACK_URL = "http://fallback.test/v1"

VALID = {
    "important": True,
    "confidence": 0.93,
    "category": "personal",
    "reason": "A friend wrote about a real meeting.",
    "notification": "From Ann: meeting today at 15:00.",
    "suspicious": False,
}
DISMISSAL = {
    "important": False,
    "confidence": 0.4,
    "category": "marketing",
    "reason": "A routine newsletter.",
    "notification": "",
}


@pytest.fixture(autouse=True)
def clean_usage():
    llm.resting.clear()
    usage._calls.clear()
    usage._requests.clear()
    yield
    usage._calls.clear()
    usage._requests.clear()
    llm.resting.clear()


class Model:
    """A fake endpoint: answers what the test queued and keeps every request body."""

    def __init__(self, answers: list) -> None:
        self.answers = list(answers)
        self.bodies: list[dict] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        value = self.answers.pop(0) if self.answers else 500
        if isinstance(value, int):
            return httpx.Response(value, text="refused")
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": value}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 15},
        })


def make_state(
    primary_answers: list, fallback_answers: list | None = None, *, roles: dict | None = None,
) -> SimpleNamespace:
    primary = Model(primary_answers)
    fallback = Model(fallback_answers) if fallback_answers is not None else None
    overrides = model_settings.ModelSettings(
        role_endpoints=dict(model_settings.DEFAULT_ROLE_ENDPOINTS if roles is None else roles),
        primary=model_settings.SavedEndpoint(url=PRIMARY_URL, model="primary-model"),
        fallback=(
            model_settings.SavedEndpoint(url=FALLBACK_URL, model="fallback-model")
            if fallback is not None else None
        ),
        fallback_mode="custom" if fallback is not None else "deployment",
    )
    settings = model_settings.resolve(
        Settings(
            api_key="fixture",
            primary=Backend(url="http://deployment.test/v1", model="deployment-model"),
        ),
        overrides,
        SecretBox(Fernet.generate_key().decode()),
    )

    def handle(request: httpx.Request) -> httpx.Response:
        if fallback is not None and str(request.url).startswith(FALLBACK_URL):
            return fallback.answer(request)
        return primary.answer(request)

    state = SimpleNamespace(
        settings=settings,
        # The classifier must read the saved map it is given, not rebuild one from nothing.
        model_overrides=overrides,
        model_role_endpoints=dict(overrides.role_endpoints),
        db=None,
        primary=primary,
        fallback=fallback,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handle), trust_env=False),
    )
    return state


def mail(**overrides) -> ExtractedMail:
    values = {
        "from_addr": "ann@friend.example",
        "from_name": "Ann",
        "to": "me@home.example",
        "subject": "Lunch today?",
        "text": "Shall we meet at 15:00?",
        "body_source": "text_plain",
    }
    values.update(overrides)
    return ExtractedMail(**values)


def profile(**overrides) -> Profile:
    values = {"id": 1, "person_key": "owner", "name": "Personal mail"}
    values.update(overrides)
    return Profile(**values)


def run(state, prof: Profile, message: ExtractedMail, **kwargs) -> classifier.ClassifyResult:
    async def main() -> classifier.ClassifyResult:
        try:
            return await classifier.classify(state, prof, message, **kwargs)
        finally:
            await state.client.aclose()

    return asyncio.run(main())


def test_primary_valid_answer_is_used():
    state = make_state([json.dumps(VALID)])
    result = run(state, profile(), mail())

    assert result.error is None
    assert result.model_role == "primary"
    assert result.model_name == "primary-model"
    assert result.classification is not None
    assert result.classification.important is True
    assert result.classification.category == "personal"
    assert result.classification.model_name == "primary-model"
    assert isinstance(result.latency_ms, int) and result.latency_ms >= 0
    assert len(state.primary.bodies) == 1
    assert state.fallback is None


# 04 §4.4, written out as the plan prints it, so the test compares against the contract and
# not against the module's own constant.
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "important": {"type": "boolean"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "category": {"type": "string", "enum": [
            "security", "financial", "work", "personal", "health", "appointment", "delivery",
            "infrastructure", "marketing", "newsletter", "social", "spam", "other",
        ]},
        "reason": {"type": "string", "maxLength": 600},
        "notification": {"type": "string", "maxLength": 1500},
        "suspicious": {"type": "boolean"},
    },
    "required": ["important", "confidence", "category", "reason", "notification"],
    "additionalProperties": False,
}


def test_response_format_matches_the_plan_schema():
    state = make_state([json.dumps(VALID)])
    run(state, profile(), mail())
    body = state.primary.bodies[0]
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "mailtriage_classification", "schema": PLAN_SCHEMA, "strict": True},
    }
    assert body["max_tokens"] == 2000
    assert "temperature" not in body
    assert "tools" not in body
    assert body["chat_template_kwargs"] == {"enable_thinking": False}


def test_invalid_primary_json_falls_back():
    state = make_state(["not json at all"], [json.dumps(VALID)])
    result = run(state, profile(), mail())

    assert result.error is None
    assert result.model_role == "fallback"
    assert result.model_name == "fallback-model"
    assert result.classification is not None and result.classification.important is True
    assert len(state.primary.bodies) == 1
    assert len(state.fallback.bodies) == 1
    assert result.raw_if_invalid is None


def test_both_roles_down_is_an_error_with_no_classification():
    state = make_state([503], [503])
    result = run(state, profile(), mail())

    assert result.classification is None
    assert result.error
    assert result.model_role == "fallback"


def test_both_invalid_keeps_the_raw_answer():
    state = make_state(["not json"], ["{still not json"])
    result = run(state, profile(), mail())

    assert result.classification is None
    assert result.error
    assert result.raw_if_invalid == "{still not json"


def test_images_are_not_sent_without_vision():
    state = make_state([json.dumps(VALID)])
    picture = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    run(state, profile(), mail(), images=[picture])

    body = state.primary.bodies[0]
    content = body["messages"][-1]["content"]
    assert isinstance(content, str)
    assert "Images not sent: model has no vision" in content
    assert "(1 not attached)" in content
    # ``{image_count}`` is the count of what is attached: none.
    assert "Images in the email (0 attached" in content
    assert "image_url" not in json.dumps(body)
    assert picture not in json.dumps(body)


def test_no_pictures_supplied_leaves_the_summary_unchanged():
    state = make_state([json.dumps(VALID)])
    run(state, profile(), mail())
    content = state.primary.bodies[0]["messages"][-1]["content"]
    assert classifier.IMAGES_NOT_SENT not in content


def test_empty_message_skips_the_model():
    state = make_state([])
    result = run(state, profile(), mail(subject="", text=""))

    assert result.error is None
    assert result.classification is not None
    assert result.classification.decided_by == "empty_message"
    assert result.classification.important is True
    assert result.classification.category == "other"
    assert state.primary.bodies == []


def test_uncertain_dismissal_is_safeguarded():
    state = make_state([json.dumps(DISMISSAL)])
    result = run(state, profile(uncertain_threshold=0.8), mail())

    assert result.classification is not None
    assert result.classification.important is True
    assert result.classification.upgraded is True
    assert result.classification.reason.startswith("Uncertain dismissal (confidence 0.40): ")
    assert "uncertain" in result.classification.notification.lower()


def test_confident_dismissal_stays_not_important():
    state = make_state([json.dumps({**DISMISSAL, "confidence": 0.95})])
    result = run(state, profile(uncertain_threshold=0.8), mail())

    assert result.classification is not None
    assert result.classification.important is False
    assert result.classification.upgraded is False


def test_trusted_sender_forces_important():
    state = make_state([json.dumps(DISMISSAL)])
    prof = profile(trusted_senders="ann@friend.example", trusted_always_important=True)
    result = run(state, prof, mail())

    assert result.classification is not None
    assert result.classification.important is True
    assert result.classification.decided_by == "trusted_sender"


def test_calls_are_metered_under_postmaster():
    state = make_state([json.dumps(VALID)])
    run(state, profile(), mail())

    [call] = usage._calls
    assert call["agent"] == "postmaster"
    assert call["agent_kind"] == "hive"
    assert (call["prompt_tokens"], call["completion_tokens"], call["ok"]) == (120, 15, True)


def test_mail_text_stays_in_the_user_message():
    state = make_state([json.dumps(VALID)])
    run(state, profile(), mail())
    messages = state.primary.bodies[0]["messages"]
    assert "Lunch today?" not in messages[0]["content"]
    assert "Lunch today?" in messages[1]["content"]


def test_90_second_timeout_is_passed(monkeypatch):
    seen: dict = {}
    real = llm.complete

    async def spy(client, backend, messages, timeout, **kwargs):
        seen["timeout"] = timeout
        return await real(client, backend, messages, timeout, **kwargs)

    monkeypatch.setattr(llm, "complete", spy)
    state = make_state([json.dumps(VALID)])
    run(state, profile(), mail())
    assert seen["timeout"] == 90.0


def test_raw_invalid_answer_is_clipped_to_4000():
    long_answer = "x" * 10_000
    state = make_state([long_answer], [long_answer])
    result = run(state, profile(), mail())
    assert result.classification is None
    assert result.raw_if_invalid is not None
    assert len(result.raw_if_invalid) == 4000


def test_saved_role_map_orders_both_mapped_attempts():
    # With primary -> fallback and fallback -> primary the map swaps the endpoints: the
    # primary role asks the fallback endpoint first (and fails), the fallback role asks the
    # primary endpoint second (and succeeds). Both attempts run, in that order.
    state = make_state(
        [json.dumps(VALID)], ["not json"], roles={"primary": "fallback", "fallback": "primary"},
    )
    result = run(state, profile(), mail())

    assert result.classification is not None
    assert result.model_role == "primary"
    assert result.model_name == "primary-model"
    assert len(state.fallback.bodies) == 1
    assert len(state.primary.bodies) == 1


def test_saved_role_map_to_an_unconfigured_fallback_settles_on_primary():
    # primary -> fallback with no fallback backend, as endpoint_for_role documents: the primary
    # answers, rather than the chain being skipped as "no endpoint".
    state = make_state([json.dumps(VALID)], None, roles={"primary": "fallback", "fallback": "fallback"})
    result = run(state, profile(), mail())

    assert result.classification is not None
    assert result.error is None
    assert result.model_role == "primary"
    assert len(state.primary.bodies) == 1


def test_profile_fallback_role_asks_only_the_fallback_endpoint():
    # The fallback role fails and the primary holds an answer: the chain must not reach for it.
    state = make_state([json.dumps(VALID)], [503], roles={"primary": "primary", "fallback": "fallback"})
    result = run(state, profile(model_role="fallback"), mail())

    assert result.classification is None
    assert result.error == "upstream_503"
    assert result.model_role == "fallback"
    assert state.primary.bodies == []
    assert len(state.fallback.bodies) == 1


def test_earlier_failure_is_kept_when_no_fallback_backend_exists():
    state = make_state([503], None)
    result = run(state, profile(), mail())

    assert result.classification is None
    assert result.error == "upstream_503"
    assert result.model_role == "primary"
    assert state.primary.bodies != []


def test_final_failure_reports_the_last_attempts_latency(monkeypatch):
    # The primary invalidates; the fallback is unreachable. The result names the fallback and
    # carries the fallback's own latency, not the primary's.
    # Each attempt reads the clock once per side: (0 -> 5) primary, (20 -> 35) fallback.
    times = iter([0.0, 5.0, 20.0, 35.0])

    def clock() -> float:
        return next(times)

    monkeypatch.setattr(classifier, "perf_counter", clock)
    state = make_state(["not json"], [503])
    result = run(state, profile(), mail())

    assert result.model_role == "fallback"
    assert result.error == "upstream_503"
    # The primary's invalid answer (0.0 -> 5.0) is not reported; the fallback's own
    # (20.0 -> 35.0) is.
    assert result.latency_ms == 15_000


def test_registry_prompt_override_and_corrections_reach_the_model(monkeypatch):
    system_text = "OVERRIDE SYSTEM: judge this mail."
    template = (
        "OVERRIDE USER\nFrom: {from}\nSubject: {subject}\n"
        "<<<EMAIL_BODY\n{body}\nEMAIL_BODY>>>"
    )

    async def fake_get(key, engine=None):
        return {classifier.SYSTEM_KEY: system_text, classifier.USER_KEY: template}[key]

    monkeypatch.setattr(prompts, "get", fake_get)
    state = make_state([json.dumps(VALID)])
    correction = {
        "from_addr": "old@friend.example", "subject": "Old note", "verdict": "important", "note": "important",
    }
    run(state, profile(), mail(), corrections=[correction])

    messages = state.primary.bodies[0]["messages"]
    assert messages[0] == {"role": "system", "content": system_text}
    user = messages[1]["content"]
    assert "OVERRIDE USER" in user
    assert "PAST CORRECTIONS" in user
    assert "Old note" in user


def test_info_logs_carry_no_subject_or_body(caplog):
    state = make_state(["not json"], [json.dumps(VALID)])
    with caplog.at_level(logging.INFO, logger=classifier.LOGGER.name):
        run(state, profile(), mail())
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "invalid" in text
    assert "Lunch today?" not in text
    assert "15:00" not in text
