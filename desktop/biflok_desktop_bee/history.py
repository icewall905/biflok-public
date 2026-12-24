"""The person's own conversation with Biflok, read back for the overlay.

Home Assistant keeps one thread per person: a voice turn at a satellite that recognised the
speaker lands there, and so does a message typed in the console chat or the phone app. The
overlay only ever saw its own turns, so `HistoryReader` reads that thread over
`GET /v1/desktop/history`, with the same token and TLS rules as the speech routes (06 §6.5),
and `Overlay.add_history` adds the turns it does not show yet.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from .voice import (
    SPEECH_TIMEOUT_SECONDS,
    HttpTransport,
    VoiceError,
    _Endpoint,
    speech_url,
)

HISTORY_PATH = "/v1/desktop/history"
#: The page the overlay asks for: enough to read back a day's conversation.
HISTORY_LIMIT = 50

class HistoryError(VoiceError):
    """The thread could not be read; the overlay simply shows nothing more."""


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One overlay line from the thread: `heard` for the person, `home` for Biflok's answer."""

    turn: int
    role: str
    text: str
    channel: str


def parse_thread(payload: Any) -> list[HistoryEntry]:
    """The thread's messages as overlay entries, oldest first; anything malformed is skipped."""
    messages = payload.get("messages") if isinstance(payload, dict) else None
    found: list[HistoryEntry] = []
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict):
            continue
        turn, role, text = message.get("turn"), message.get("role"), message.get("content")
        if not isinstance(turn, int) or role not in {"user", "assistant"} or not isinstance(text, str):
            continue
        channel = message.get("channel") if isinstance(message.get("channel"), str) else ""
        found.append(HistoryEntry(turn, "heard" if role == "user" else "home", text, channel))
    return found


class HistoryReader:
    """`GET /v1/desktop/history` with the app's token; the words are never logged."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: HttpTransport | None = None,
        timeout: float = SPEECH_TIMEOUT_SECONDS,
    ) -> None:
        self._endpoint = _Endpoint(base_url, token, transport=transport, timeout=timeout)
        self.url = speech_url(base_url, HISTORY_PATH)

    async def read(self, limit: int = HISTORY_LIMIT) -> list[HistoryEntry]:
        """The newest `limit` turns of the person's thread, oldest first."""
        response = await self._endpoint.get(
            f"{self.url}?{urlencode({'limit': limit})}", failure=HistoryError
        )
        if not response.ok:
            raise HistoryError(self._endpoint.refusal(response, "history request"))
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise HistoryError("Biflok answered the history request with something else") from None
        return parse_thread(payload)
