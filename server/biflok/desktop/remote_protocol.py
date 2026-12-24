"""The phone's `/admin/api/desktop/remote` WebSocket protocol (android-app-plan/02 §A).

The Android app talks to Biflok over this socket; Biflok relays to the PC's `/v1/desktop`
session with the `remote.*` messages that live in `protocol.py` (02 §B), because that module
is shared byte for byte with the Desktop Bee client and this one is not.

`desktop/protocol-fixtures/remote/` holds one example per message here, and the Android app's
tests parse the same files, so these fixtures are the contract with the Kotlin copy.

Frames are never logged: a `frame` message is built, sent to the attached phones and dropped.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, RootModel

from .protocol import (
    PROTOCOL_VERSION,
    REMOTE_TURN_TEXT_MAX_LENGTH,
    ConfirmReason,
    ProtocolModel,
    RemoteMode,
    ResolvedBy,
)

#: Phone sockets one person may hold open; one more closes 1013.
PHONE_SOCKETS_PER_PERSON = 3

#: Largest message a phone may send; a bigger one closes 1009.
PHONE_MESSAGE_MAX_BYTES = 65_536

#: One snapshot per session this often at most; sooner is `error {code:"rate_limited"}`.
SNAPSHOT_MIN_INTERVAL_SECONDS = 0.8

#: How long a phone's snapshot waits for the PC before `error {code:"timeout"}`.
SNAPSHOT_TIMEOUT_SECONDS = 10.0

#: How long the phone has to send `hello` after the socket opens.
HELLO_TIMEOUT_SECONDS = 10.0

#: No message for this long closes 1000; the phone pings every 30 s.
PHONE_IDLE_TIMEOUT_SECONDS = 120.0

#: Turn entries one live session keeps for a phone that attaches later (memory only).
REMOTE_HISTORY_ENTRIES = 12

#: Close codes of the phone socket.
CLOSE_UNAUTHENTICATED = 4401
CLOSE_NO_PERSON = 4403
CLOSE_DISABLED = 4423

#: `error.code` values the phone socket sends.
ERROR_NOT_ATTACHED = "not_attached"
ERROR_NOT_CONTROLLABLE = "not_controllable"
ERROR_BUSY = "busy"
ERROR_OFFLINE = "offline"
ERROR_DISABLED = "disabled"
ERROR_RATE_LIMITED = "rate_limited"
ERROR_BAD_REQUEST = "bad_request"
ERROR_TIMEOUT = "timeout"

ActionState = Literal["requested", "done", "failed", "declined"]
TurnOrigin = Literal["phone", "desktop"]


# -- Phone → server -------------------------------------------------------------------------


class PhoneHello(ProtocolModel):
    type: Literal["hello"] = "hello"
    client: str = Field(max_length=120)
    version: str = Field(max_length=120)
    protocol: int = Field(default=PROTOCOL_VERSION, ge=1)


class Attach(ProtocolModel):
    type: Literal["attach"] = "attach"
    session: str


class Detach(ProtocolModel):
    type: Literal["detach"] = "detach"


class PhoneTurn(ProtocolModel):
    type: Literal["turn"] = "turn"
    id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=REMOTE_TURN_TEXT_MAX_LENGTH)
    allow_actions: bool = False
    speak: bool = False


class PhoneCancel(ProtocolModel):
    type: Literal["cancel"] = "cancel"
    re: str


class PhoneConfirm(ProtocolModel):
    type: Literal["confirm"] = "confirm"
    re: str
    ok: bool


class PhoneAnswer(ProtocolModel):
    type: Literal["answer"] = "answer"
    re: str
    text: str = Field(max_length=REMOTE_TURN_TEXT_MAX_LENGTH)


class PhoneSnapshot(ProtocolModel):
    type: Literal["snapshot"] = "snapshot"
    id: str = Field(min_length=1, max_length=64)


class PhoneWatch(ProtocolModel):
    type: Literal["watch"] = "watch"
    on: bool


class PhonePing(ProtocolModel):
    type: Literal["ping"] = "ping"


PhoneMessage = Annotated[
    PhoneHello | Attach | Detach | PhoneTurn | PhoneCancel | PhoneConfirm | PhoneAnswer | PhoneSnapshot | PhoneWatch | PhonePing,
    Field(discriminator="type"),
]


# -- Server → phone -------------------------------------------------------------------------


class SessionItem(ProtocolModel):
    """One live Desktop Bee session as a phone sees it (02 §A `sessions.items`)."""

    id: str
    person: str
    person_name: str
    platform: str
    client_version: str
    started_at: str
    #: What the owner calls that computer (its hostname unless named in the app); None
    #: from a client that predates the setting.
    device_name: str | None = None
    mode: RemoteMode = "idle"
    remote_allowed: bool = False
    controllable: bool = False
    busy: bool = False
    active_app: str | None = None


class RemoteHistoryEntry(ProtocolModel):
    role: Literal["user", "assistant"]
    text: str
    at: str


class PhoneWelcome(ProtocolModel):
    type: Literal["welcome"] = "welcome"
    person: str
    role: str
    remote_enabled: bool = True


class Sessions(ProtocolModel):
    type: Literal["sessions"] = "sessions"
    items: list[SessionItem] = Field(default_factory=list)


class Attached(ProtocolModel):
    type: Literal["attached"] = "attached"
    session: str
    state: SessionItem
    history: list[RemoteHistoryEntry] = Field(default_factory=list)


class SessionState(ProtocolModel):
    type: Literal["session.state"] = "session.state"
    session: str
    state: SessionItem


class SessionEnded(ProtocolModel):
    type: Literal["session.ended"] = "session.ended"
    session: str
    reason: str = ""


class TurnStarted(ProtocolModel):
    type: Literal["turn.started"] = "turn.started"
    id: str
    origin: TurnOrigin = "desktop"
    text: str = ""


class PhoneTurnStatus(ProtocolModel):
    type: Literal["turn.status"] = "turn.status"
    re: str
    state: Literal["thinking", "acting", "waiting_user"]
    step: int = Field(default=0, ge=0)


class PhoneTurnDelta(ProtocolModel):
    type: Literal["turn.delta"] = "turn.delta"
    re: str
    text: str


class PhoneAction(ProtocolModel):
    type: Literal["action"] = "action"
    id: str
    re: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    why: str | None = None
    needs_confirmation: bool = False
    state: ActionState = "requested"
    error: str | None = None


class ConfirmRequest(ProtocolModel):
    type: Literal["confirm.request"] = "confirm.request"
    id: str
    re: str | None = None
    text: str
    reason: ConfirmReason = "irreversible"


class ConfirmResolved(ProtocolModel):
    type: Literal["confirm.resolved"] = "confirm.resolved"
    re: str
    ok: bool
    by: ResolvedBy


class AskRequest(ProtocolModel):
    type: Literal["ask.request"] = "ask.request"
    id: str
    re: str | None = None
    question: str


class AskResolved(ProtocolModel):
    type: Literal["ask.resolved"] = "ask.resolved"
    re: str
    by: ResolvedBy


class Frame(ProtocolModel):
    """One screen image for the phone; `private` means the PC withheld it (data is null)."""

    type: Literal["frame"] = "frame"
    re: str
    at: str
    data: str | None = None
    private: bool = False


class PhoneTurnReply(ProtocolModel):
    type: Literal["turn.reply"] = "turn.reply"
    re: str
    text: str = ""
    stopped: str | None = None
    steps: int = Field(default=0, ge=0)


class PhoneError(ProtocolModel):
    type: Literal["error"] = "error"
    re: str | None = None
    code: str
    message: str = ""
    retry_after: float | None = None


class PhonePong(ProtocolModel):
    type: Literal["pong"] = "pong"


ServerToPhone = Annotated[
    PhoneWelcome | Sessions | Attached | SessionState | SessionEnded | TurnStarted | PhoneTurnStatus | PhoneTurnDelta | PhoneAction | ConfirmRequest | ConfirmResolved | AskRequest | AskResolved | Frame | PhoneTurnReply | PhoneError | PhonePong,
    Field(discriminator="type"),
]

PHONE_MESSAGE_TYPES = (
    "hello", "attach", "detach", "turn", "cancel", "confirm", "answer", "snapshot", "watch",
    "ping",
)
SERVER_TO_PHONE_TYPES = (
    "welcome", "sessions", "attached", "session.state", "session.ended", "turn.started",
    "turn.status", "turn.delta", "action", "confirm.request", "confirm.resolved",
    "ask.request", "ask.resolved", "frame", "turn.reply", "error", "pong",
)


class PhoneEnvelope(RootModel[PhoneMessage]):
    model_config = ConfigDict(hide_input_in_errors=True)


class ServerToPhoneEnvelope(RootModel[ServerToPhone]):
    model_config = ConfigDict(hide_input_in_errors=True)


def parse_phone_message(data: str | bytes) -> PhoneMessage:
    """Validate one phone message (raises `pydantic.ValidationError`)."""
    return PhoneEnvelope.model_validate_json(data).root


def parse_server_to_phone(data: str | bytes) -> ServerToPhone:
    """Validate one message Biflok sends a phone (tests and fixtures)."""
    return ServerToPhoneEnvelope.model_validate_json(data).root


__all__ = [name for name in dir() if not name.startswith("_") and name not in {
    "annotations", "Annotated", "Any", "Literal", "Union", "ConfigDict", "Field", "RootModel",
}]
