"""The mirrored protocol modules: one checked-in schema, two copies that must not drift."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from biflok_desktop_bee import protocol

DESKTOP = Path(__file__).resolve().parents[1]
SCHEMA_FIXTURE = DESKTOP / "protocol-fixtures" / "schema.json"
CLIENT_MODULE = DESKTOP / "biflok_desktop_bee" / "protocol.py"
SERVER_MODULE = DESKTOP.parent / "server" / "biflok" / "desktop" / "protocol.py"


def test_the_schema_fixture_matches_this_module():
    assert json.loads(json.dumps(protocol.message_json_schema())) == json.loads(
        SCHEMA_FIXTURE.read_text(encoding="utf-8")
    )


def test_the_schema_fixture_carries_the_protocol_version():
    schema = json.loads(SCHEMA_FIXTURE.read_text(encoding="utf-8"))

    assert schema["protocol"] == protocol.PROTOCOL_VERSION
    assert set(schema) == {"protocol", "client", "server"}


@pytest.mark.skipif(
    not SERVER_MODULE.exists(), reason="the server copy of the module is not in this checkout"
)
def test_the_two_protocol_copies_are_byte_identical():
    assert SERVER_MODULE.read_bytes() == CLIENT_MODULE.read_bytes()
