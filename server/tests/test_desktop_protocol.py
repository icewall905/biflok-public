"""The server side of the `/v1/desktop` protocol: fixtures, limits and the shared schema."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from biflok.desktop import protocol

FIXTURES = Path(__file__).resolve().parents[2] / "desktop" / "protocol-fixtures"
VALID_FIXTURES = sorted((FIXTURES / "valid").glob("*.json"))
INVALID_FIXTURES = sorted((FIXTURES / "invalid").glob("*.json"))

#: Which validation failure each invalid fixture is meant to show: all six must be different.
INVALID_EXPECTATIONS = {
    "bad_frame": "value_error",
    "bad_type": "union_tag_invalid",
    "missing_required": "missing",
    "out_of_range": "less_than_equal",
    "unknown_field": "extra_forbidden",
    "wrong_literal": "literal_error",
}

#: The "Limits" table of 02-protocol.md, as the server enforces it.
LIMITS = {
    "PROTOCOL_VERSION": 1,
    "MESSAGE_MAX_BYTES": 8 * 1024 * 1024,
    "FRAME_MAX_BYTES": 3_145_728,
    "FRAME_WIDTH": 1280,
    "FRAME_HEIGHT": 720,
    "FRAME_MAX_WIDTH": 3840,
    "FRAME_MAX_HEIGHT": 2400,
    "SOCKETS_PER_TOKEN": 2,
    "TURNS_IN_FLIGHT": 1,
    "OBSERVATIONS_PER_MINUTE": 6,
    "MAX_STEPS_DEFAULT": 25,
    "MAX_STEPS_MIN": 1,
    "MAX_STEPS_MAX": 60,
    "IDLE_TIMEOUT_SECONDS": 120,
    "ACTION_RESULT_TIMEOUT_SECONDS": 30,
    "PING_INTERVAL_SECONDS": 30,
}


def test_there_is_one_valid_fixture_per_message_type():
    assert {path.stem for path in VALID_FIXTURES} == set(protocol.CLIENT_MESSAGE_TYPES) | set(
        protocol.SERVER_MESSAGE_TYPES
    )


@pytest.mark.parametrize("path", VALID_FIXTURES, ids=lambda path: path.stem)
def test_a_valid_fixture_parses_in_its_own_direction(path):
    raw = path.read_text(encoding="utf-8")

    message = protocol.parse_message(raw)

    assert message.type == path.stem
    assert protocol.parse_message(message.model_dump_json()) == message
    if path.stem in protocol.CLIENT_MESSAGE_TYPES:
        assert protocol.parse_client_message(raw) == message
        with pytest.raises(ValidationError):
            protocol.parse_server_message(raw)
    else:
        assert protocol.parse_server_message(raw) == message
        with pytest.raises(ValidationError):
            protocol.parse_client_message(raw)


@pytest.mark.parametrize("path", INVALID_FIXTURES, ids=lambda path: path.stem)
def test_an_invalid_fixture_is_refused(path):
    with pytest.raises(ValidationError) as raised:
        protocol.parse_message(path.read_text(encoding="utf-8"))

    assert INVALID_EXPECTATIONS[path.stem] in {error["type"] for error in raised.value.errors()}


def test_the_six_invalid_fixtures_each_show_a_different_failure():
    assert {path.stem for path in INVALID_FIXTURES} == set(INVALID_EXPECTATIONS)
    assert len(set(INVALID_EXPECTATIONS.values())) == len(INVALID_EXPECTATIONS)


def test_the_limits_match_the_plan():
    assert {name: getattr(protocol, name) for name in LIMITS} == LIMITS


def test_the_schema_fixture_matches_this_module():
    assert json.loads(json.dumps(protocol.message_json_schema())) == json.loads(
        (FIXTURES / "schema.json").read_text(encoding="utf-8")
    )


def test_the_two_protocol_copies_are_byte_identical():
    client_module = FIXTURES.parent / "biflok_desktop_bee" / "protocol.py"
    server_module = Path(__file__).resolve().parents[1] / "biflok" / "desktop" / "protocol.py"

    assert client_module.read_bytes() == server_module.read_bytes()


def test_a_frame_never_reaches_an_error_message_or_a_traceback():
    # 06 §6.5: frames are never logged, so a validation error must not quote one.
    raw = '{"type": "observe", "id": "1", "frame": "data:image/jpeg;base64,***not-base64***"}'

    with pytest.raises(ValidationError) as raised:
        protocol.parse_client_message(raw)

    assert "not-base64" not in str(raised.value)
