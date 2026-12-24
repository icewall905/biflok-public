"""Every protocol fixture, through the client's copy of the models."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from biflok_desktop_bee import protocol

FIXTURES = Path(__file__).resolve().parents[1] / "protocol-fixtures"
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


def _data_url(image_format: str, size: tuple[int, int]) -> str:
    buffer = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buffer, format=image_format)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/{image_format.lower()};base64,{encoded}"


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


def test_a_frame_never_reaches_an_error_message_or_a_traceback():
    # 06 §6.5: frames are never logged, so a validation error must not quote one.
    raw = '{"type": "observe", "id": "1", "frame": "data:image/jpeg;base64,***not-base64***"}'

    with pytest.raises(ValidationError) as raised:
        protocol.parse_client_message(raw)

    assert "not-base64" not in str(raised.value)
    assert "not-base64" not in repr(raised.value)


@pytest.mark.parametrize("image_format, size", [("JPEG", (1280, 720)), ("PNG", (40, 30)),
                                                ("WEBP", (64, 48))])
def test_jpeg_png_and_webp_frames_are_accepted(image_format, size):
    data_url = _data_url(image_format, size)

    message = protocol.parse_client_message(
        json.dumps({"type": "observe", "id": "1", "frame": data_url})
    )

    assert message.frame == data_url
    assert protocol.validate_frame_data_url(data_url) == data_url
    assert protocol.frame_pixel_size(base64.b64decode(data_url.split(",", 1)[1]),
                                     f"image/{image_format.lower()}") == size


def test_a_frame_larger_than_3840x2400_is_refused():
    data_url = _data_url("PNG", (3841, 720))

    with pytest.raises(ValidationError, match="the limit is 3840x2400"):
        protocol.parse_client_message(
            json.dumps({"type": "observe", "id": "1", "frame": data_url})
        )


def test_a_frame_over_the_byte_limit_is_refused():
    # One byte past 1.5 MiB of decoded payload, inside a data URL the model must reject.
    payload = base64.b64encode(b"\x00" * (protocol.FRAME_MAX_BYTES + 1)).decode("ascii")
    message = json.dumps(
        {"type": "observe", "id": "1", "frame": f"data:image/png;base64,{payload}"}
    )

    with pytest.raises(ValidationError, match=f"the limit is {protocol.FRAME_MAX_BYTES}"):
        protocol.parse_client_message(message)


def test_history_is_capped_at_twelve_entries():
    history = [{"role": "user", "text": f"message {index}"} for index in range(13)]
    message = json.dumps(
        {"type": "turn.start", "id": "1", "text": "hi", "allow_actions": False,
         "history": history}
    )

    with pytest.raises(ValidationError, match="at most 12 items"):
        protocol.parse_client_message(message)


def test_a_why_longer_than_120_characters_is_refused():
    message = json.dumps(
        {"type": "action.request", "id": "1", "re": "2", "tool": "desktop.click",
         "args": {"x": 1, "y": 2}, "why": "w" * 121}
    )

    with pytest.raises(ValidationError, match="at most 120 characters"):
        protocol.parse_server_message(message)
