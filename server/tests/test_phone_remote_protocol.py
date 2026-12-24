"""The phone socket's protocol and the `remote.*` additions to `/v1/desktop`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from biflok.desktop import protocol, remote_protocol

FIXTURES = Path(__file__).resolve().parents[2] / "desktop" / "protocol-fixtures" / "remote"
PHONE = sorted((FIXTURES / "phone").glob("*.json"))
SERVER = sorted((FIXTURES / "server").glob("*.json"))


def test_every_phone_message_type_has_a_fixture():
    assert {path.stem for path in PHONE} == set(remote_protocol.PHONE_MESSAGE_TYPES)
    assert {path.stem for path in SERVER} == set(remote_protocol.SERVER_TO_PHONE_TYPES)


@pytest.mark.parametrize("path", PHONE, ids=lambda path: path.stem)
def test_a_phone_fixture_parses(path):
    message = remote_protocol.parse_phone_message(path.read_text(encoding="utf-8"))
    assert message.type == path.stem
    assert remote_protocol.parse_phone_message(message.model_dump_json()) == message


@pytest.mark.parametrize("path", SERVER, ids=lambda path: path.stem)
def test_a_server_to_phone_fixture_parses(path):
    message = remote_protocol.parse_server_to_phone(path.read_text(encoding="utf-8"))
    assert message.type == path.stem
    assert remote_protocol.parse_server_to_phone(message.model_dump_json()) == message


def test_unknown_fields_are_refused():
    raw = json.loads((FIXTURES / "phone" / "turn.json").read_text(encoding="utf-8"))
    raw["force"] = True
    with pytest.raises(ValidationError):
        remote_protocol.parse_phone_message(json.dumps(raw))


def test_turn_text_is_capped():
    with pytest.raises(ValidationError):
        remote_protocol.parse_phone_message(json.dumps(
            {"type": "turn", "id": "t", "text": "x" * (protocol.REMOTE_TURN_TEXT_MAX_LENGTH + 1)}))


def test_a_turn_start_without_origin_is_still_a_desktop_turn():
    raw = (FIXTURES.parent / "valid" / "turn.start.json").read_text(encoding="utf-8")
    message = protocol.parse_client_message(raw)
    assert message.origin == "desktop" and message.remote_id is None


def test_a_phone_turn_start_carries_its_origin():
    raw = json.loads((FIXTURES.parent / "valid" / "turn.start.json").read_text(encoding="utf-8"))
    raw.update(origin="phone", remote_id="p1")
    message = protocol.parse_client_message(json.dumps(raw))
    assert (message.origin, message.remote_id) == ("phone", "p1")


@pytest.mark.parametrize("kind", ["remote.state", "confirm.pending", "confirm.done", "ask.pending",
                                  "ask.done", "snapshot.result"])
def test_the_new_client_messages_go_client_to_server(kind):
    raw = (FIXTURES.parent / "valid" / f"{kind}.json").read_text(encoding="utf-8")
    assert protocol.parse_client_message(raw).type == kind


@pytest.mark.parametrize("kind", ["remote.turn", "remote.cancel", "remote.confirm", "remote.answer",
                                  "remote.snapshot", "remote.watch", "remote.attached", "notice"])
def test_the_new_server_messages_go_server_to_client(kind):
    raw = (FIXTURES.parent / "valid" / f"{kind}.json").read_text(encoding="utf-8")
    assert protocol.parse_server_message(raw).type == kind


def test_the_limits():
    assert remote_protocol.PHONE_SOCKETS_PER_PERSON == 3
    assert remote_protocol.PHONE_MESSAGE_MAX_BYTES == 65_536
    assert protocol.REMOTE_ACTION_RESULT_TIMEOUT_SECONDS == 180
    assert protocol.REMOTE_CONFIRM_TIMEOUT_SECONDS == 150
    assert (remote_protocol.CLOSE_UNAUTHENTICATED, remote_protocol.CLOSE_NO_PERSON,
            remote_protocol.CLOSE_DISABLED) == (4401, 4403, 4423)
