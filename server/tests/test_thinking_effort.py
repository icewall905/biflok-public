"""Thinking settings reach the wire, and a thinking call gets room to think before it answers."""

import json

import httpx
import pytest

from biflok.config import Backend
from biflok.llm import THINKING_ALLOWANCE, completion_request, limit_model_output
from biflok.model_settings import EndpointUpdate


def body(backend: Backend, **kwargs) -> dict:
    request = completion_request(httpx.AsyncClient(), backend, [{"role": "user", "content": "hi"}],
                                 stream=False, **kwargs)
    return json.loads(request.content)


def test_thinking_on_by_default_gets_an_allowance_and_no_effort():
    sent = body(Backend(url="http://m.test/v1", model="m"))
    assert sent["max_tokens"] == 384 + THINKING_ALLOWANCE[None]
    assert "reasoning_effort" not in sent and "chat_template_kwargs" not in sent


@pytest.mark.parametrize("effort", ["low", "high", "xhigh"])
def test_effort_is_sent_and_sizes_the_allowance(effort):
    sent = body(Backend(url="http://m.test/v1", model="m", thinking_effort=effort))
    assert sent["reasoning_effort"] == effort
    assert sent["max_tokens"] == 384 + THINKING_ALLOWANCE[effort]


def test_disabled_thinking_keeps_the_reply_cap_and_sends_no_effort():
    sent = body(Backend(url="http://m.test/v1", model="m", disable_thinking=True, thinking_effort="high"))
    assert sent["max_tokens"] == 384
    assert sent["chat_template_kwargs"] == {"enable_thinking": False}
    assert "reasoning_effort" not in sent


def test_caller_turning_thinking_off_wins():
    sent = body(Backend(url="http://m.test/v1", model="m", thinking_effort="high"), thinking=False)
    assert sent["max_tokens"] == 384 and "reasoning_effort" not in sent


def test_allowance_is_held_to_the_output_budget():
    with limit_model_output(1000):
        sent = body(Backend(url="http://m.test/v1", model="m"))
    assert sent["max_tokens"] == 1000


def test_saved_endpoint_rejects_an_unknown_effort():
    with pytest.raises(ValueError):
        EndpointUpdate(url="http://m.test/v1", model="m", thinking_effort="medium")
