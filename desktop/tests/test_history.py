"""The person's own thread with Biflok, read back so the overlay shows recognised voice turns."""

from __future__ import annotations

import asyncio
import json

import pytest
from test_voice import FakeTransport

from biflok_desktop_bee.history import HistoryError, HistoryReader, parse_thread
from biflok_desktop_bee.voice import HttpResponse

TOKEN = "rtn_history_fixture_token"
BASE = "https://biflok.example"
THREAD = {
    "next_before": None,
    "messages": [
        {"id": "6:user", "turn": 6, "at": "2026-12-22T09:30:00+00:00", "channel": "voice",
         "role": "user", "content": "Turn on the office lamp"},
        {"id": "6:assistant", "turn": 6, "at": "2026-12-22T09:30:00+00:00", "channel": "voice",
         "role": "assistant", "content": "The office lamp is on."},
        {"turn": "bad", "role": "user", "content": "skipped"},
    ],
}


def test_the_reader_gets_the_thread_with_the_token_in_the_header_only():
    transport = FakeTransport(HttpResponse(200, json.dumps(THREAD).encode()))
    reader = HistoryReader(BASE, TOKEN, transport=transport)
    entries = asyncio.run(reader.read())
    call = transport.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "https://biflok.example/v1/desktop/history?limit=50"
    assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in call["url"]
    assert [(e.turn, e.role, e.channel, e.text) for e in entries] == [
        (6, "heard", "voice", "Turn on the office lamp"),
        (6, "home", "voice", "The office lamp is on."),
    ]


def test_a_refusal_is_one_error_without_the_token():
    transport = FakeTransport(HttpResponse(401, b'{"detail": "Connect with a Desktop API token."}'))
    with pytest.raises(HistoryError) as raised:
        asyncio.run(HistoryReader(BASE, TOKEN, transport=transport).read())
    assert "401" in str(raised.value)
    assert TOKEN not in str(raised.value)


def test_a_malformed_thread_is_empty():
    assert parse_thread({"messages": "nope"}) == []
    assert parse_thread(None) == []
