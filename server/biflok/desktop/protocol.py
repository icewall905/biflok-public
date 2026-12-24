"""The `/v1/desktop` WebSocket protocol, shared by the client and Biflok (02-protocol.md).

This module exists twice, byte for byte:

    server/biflok/desktop/protocol.py       (Biflok reads client messages, writes server ones)
    desktop/biflok_desktop_bee/protocol.py  (the app writes client messages, reads server ones)

Change one, copy it over the other. `desktop/protocol-fixtures/schema.json` pins the generated
JSON schema, `desktop/protocol-fixtures/` holds one valid example per message plus malformed
ones, and both sides' tests compare against those files, so a drift between the copies fails a
test instead of a session.

Every message has `type`, and every message that answers something carries `re`, the id it
answers. Ids are opaque strings (UUID4 from the sender). All models forbid unknown fields, and
image payloads never appear in an error message or a log line.
"""

from __future__ import annotations

import base64
import binascii
from typing import Annotated, Any, Literal, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, RootModel, TypeAdapter

# -- Limits (02-protocol.md "Limits") -------------------------------------------------------

#: What `hello.protocol` must carry in this version; unknown majors are refused.
PROTOCOL_VERSION = 1

#: Largest JSON message either side accepts; a bigger one closes the socket with 1009.
MESSAGE_MAX_BYTES = 8 * 1024 * 1024

#: Largest decoded frame accepted in a data URL; bigger ones are `error {code:"bad_frame"}`.
FRAME_MAX_BYTES = 3_145_728  # 3 MiB

#: What the model sees by default: the frame, never the raw screen. The client may pick a bigger
#: frame (Settings › frame size) up to `FRAME_MAX_WIDTH`×`FRAME_MAX_HEIGHT`; `hello.screen` says
#: which, and coordinates are pixels of that frame.
FRAME_WIDTH = 1280
FRAME_HEIGHT = 720
FRAME_MAX_WIDTH = 3840
FRAME_MAX_HEIGHT = 2400

#: The longest device name a client may send in its hello.
DEVICE_NAME_MAX = 64

#: Sockets one token may hold open at once; one more closes the oldest with 1013.
SOCKETS_PER_TOKEN = 2

#: Turns in flight per session; a second `turn.start` is `error {code:"busy"}`.
TURNS_IN_FLIGHT = 1

#: Observation requests the server serves per session per minute.
OBSERVATIONS_PER_MINUTE = 6

#: Observation requests the client aims for at most, per minute (the server allows 6).
OBSERVATIONS_PER_MINUTE_CLIENT = 3

#: The default observer cadence the server advertises in `welcome.settings` (01: one per 20 s).
OBSERVE_MIN_SECONDS_DEFAULT = 20

#: Steps per turn: the default cap, and the bounds an admin may set (`desktop.max_steps`).
MAX_STEPS_DEFAULT = 25
MAX_STEPS_MIN = 1
MAX_STEPS_MAX = 60

#: A session with no message for this long is closed with 1000; clients ping every 30 s.
IDLE_TIMEOUT_SECONDS = 120
PING_INTERVAL_SECONDS = 30

#: How long the server waits for `action.result` before the turn ends `client_timeout`.
ACTION_RESULT_TIMEOUT_SECONDS = 30

#: The same wait for a turn the phone started: its confirmations may be answered on the phone,
#: and the client's own confirm card waits REMOTE_CONFIRM_TIMEOUT_SECONDS before it declines.
REMOTE_ACTION_RESULT_TIMEOUT_SECONDS = 180
REMOTE_CONFIRM_TIMEOUT_SECONDS = 150

#: The longest turn text a phone may send (android-app-plan/02 §A).
REMOTE_TURN_TEXT_MAX_LENGTH = 4000

#: The `hello.capabilities` entry that says the client takes `remote.*` messages.
CAPABILITY_REMOTE = "remote"

#: `error.code` values named by the protocol; other codes may be added by the server.
ERROR_BAD_FRAME = "bad_frame"
ERROR_BUSY = "busy"
ERROR_RATE_LIMITED = "rate_limited"
ERROR_PROTOCOL = "protocol"

#: WebSocket close codes from the "On breach" column.
CLOSE_IDLE = 1000
CLOSE_PROTOCOL_ERROR = 1002
CLOSE_POLICY_VIOLATION = 1008
CLOSE_MESSAGE_TOO_BIG = 1009
CLOSE_TRY_AGAIN_LATER = 1013

#: Limits inside single messages.
WHY_MAX_LENGTH = 120
HISTORY_MAX_ENTRIES = 12
TYPE_TEXT_MAX_LENGTH = 500

#: The tools that drive the desktop; the client executes them, the server never does (02).
DESKTOP_TOOLS = (
    "desktop.ask_user",
    "desktop.click",
    "desktop.done",
    "desktop.drag",
    "desktop.key",
    "desktop.look",
    "desktop.move",
    "desktop.open",
    "desktop.scroll",
    "desktop.type",
    "desktop.type_submit",
    "desktop.wait",
)


# -- Frame data URLs ------------------------------------------------------------------------


_FRAME_MEDIA_TYPES = ("image/jpeg", "image/png", "image/webp")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8"
_RIFF_MAGIC = b"RIFF"
_WEBP_MAGIC = b"WEBP"
# Start-of-frame markers carry the JPEG's height and width; C4, C8 and CC are DHT, JPG and DAC.
_JPEG_SOF_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def frame_pixel_size(data: bytes, media_type: str) -> tuple[int, int]:
    """Read a JPEG, PNG or WebP header and return (width, height) without decoding pixels."""
    if media_type == "image/png":
        return _png_size(data)
    if media_type == "image/jpeg":
        return _jpeg_size(data)
    if media_type == "image/webp":
        return _webp_size(data)
    raise ValueError(f"frame media type must be one of {_FRAME_MEDIA_TYPES}, not {media_type!r}")


def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or not data.startswith(_PNG_MAGIC) or data[12:16] != b"IHDR":
        raise ValueError("frame is not a readable PNG")
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def _jpeg_size(data: bytes) -> tuple[int, int]:
    if not data.startswith(_JPEG_MAGIC):
        raise ValueError("frame is not a readable JPEG")
    position = 2
    while position + 4 <= len(data):
        if data[position] != 0xFF:
            raise ValueError("frame is not a readable JPEG")
        marker = data[position + 1]
        if marker == 0xFF:  # fill byte before the real marker
            position += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a length
            position += 2
            continue
        segment_length = int.from_bytes(data[position + 2 : position + 4], "big")
        if segment_length < 2:
            raise ValueError("frame is not a readable JPEG")
        if marker in _JPEG_SOF_MARKERS:
            if position + 9 > len(data):
                break
            height = int.from_bytes(data[position + 5 : position + 7], "big")
            width = int.from_bytes(data[position + 7 : position + 9], "big")
            return width, height
        if marker == 0xDA:  # start of scan: no frame header before the pixels
            break
        position += 2 + segment_length
    raise ValueError("frame is not a readable JPEG")


def _webp_size(data: bytes) -> tuple[int, int]:
    if len(data) < 30 or not data.startswith(_RIFF_MAGIC) or data[8:12] != _WEBP_MAGIC:
        raise ValueError("frame is not a readable WebP")
    chunk = data[12:16]
    if chunk == b"VP8 ":  # lossy: start code, then 14-bit width and height
        if data[23:26] != b"\x9d\x01\x2a":
            raise ValueError("frame is not a readable WebP")
        width = int.from_bytes(data[26:28], "little") & 0x3FFF
        height = int.from_bytes(data[28:30], "little") & 0x3FFF
        return width, height
    if chunk == b"VP8L":  # lossless: signature, then two 14-bit values minus one
        if data[20] != 0x2F:
            raise ValueError("frame is not a readable WebP")
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X":  # extended: 24-bit canvas size minus one
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    raise ValueError("frame is not a readable WebP")


def validate_frame_data_url(value: str) -> str:
    """Check one frame data URL: media type, base64, byte size and pixel size.

    The payload is never echoed in the error: a frame must not reach a log line or a traceback
    (06 §6.5).
    """
    if not value.startswith("data:"):
        raise ValueError("frame must be a data URL: data:image/jpeg;base64,<payload>")
    header, separator, payload = value[5:].partition(",")
    if not separator:
        raise ValueError("frame data URL has no `,` before the payload")
    media_type, _, parameters = header.partition(";")
    if media_type not in _FRAME_MEDIA_TYPES:
        raise ValueError(f"frame media type must be one of {_FRAME_MEDIA_TYPES}, not {media_type!r}")
    if parameters != "base64":
        raise ValueError("frame data URL must be base64 encoded")
    try:
        data = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("frame payload is not valid base64") from error
    if len(data) > FRAME_MAX_BYTES:
        raise ValueError(f"frame is {len(data)} bytes; the limit is {FRAME_MAX_BYTES}")
    width, height = frame_pixel_size(data, media_type)
    if width > FRAME_MAX_WIDTH or height > FRAME_MAX_HEIGHT:
        raise ValueError(
            f"frame is {width}x{height}; the limit is {FRAME_MAX_WIDTH}x{FRAME_MAX_HEIGHT}"
        )
    if width <= 0 or height <= 0:
        raise ValueError(f"frame is {width}x{height}, which is not a usable size")
    return value


#: A frame as the client sends it: a JPEG, PNG or WebP data URL within the frame limits.
FrameDataURL = Annotated[str, AfterValidator(validate_frame_data_url)]


# -- Models ---------------------------------------------------------------------------------


class ProtocolModel(BaseModel):
    """Base for every protocol model: no unknown fields, and no payload echoed in errors."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Letterbox(ProtocolModel):
    """The content rectangle inside the frame (the whole frame when it has the screen's shape)."""

    x: int = Field(ge=0)
    y: int = Field(ge=0)
    w: int = Field(gt=0)
    h: int = Field(gt=0)


class Screen(ProtocolModel):
    """The real screen and the coordinates the model works in (`hello`)."""

    width: int = Field(gt=0)
    height: int = Field(gt=0)
    frame_w: int = Field(default=FRAME_WIDTH, gt=0, le=FRAME_MAX_WIDTH)
    frame_h: int = Field(default=FRAME_HEIGHT, gt=0, le=FRAME_MAX_HEIGHT)
    letterbox: Letterbox


class WindowArea(ProtocolModel):
    """Where a window is, in pixels of the frame it goes with."""

    x: int = Field(ge=0)
    y: int = Field(ge=0)
    w: int = Field(ge=0)
    h: int = Field(ge=0)


class ActiveWindow(ProtocolModel):
    """The focused window: its app (resource class), its caption and, when known, its place.

    A client that sends `area` needs a server that knows it, so the server is updated first.
    """

    app: str
    title: str = ""
    area: WindowArea | None = None


class NoteEntry(ProtocolModel):
    """One background note or observation. `at` is an ISO-8601 timestamp string."""

    at: str
    text: str
    app: str | None = None


class TurnContext(ProtocolModel):
    """What the client adds to a turn: the session summary, recent notes and pinned notes."""

    summary: str = ""
    notes: list[NoteEntry] = Field(default_factory=list)
    pinned: list[str] = Field(default_factory=list)


class HistoryEntry(ProtocolModel):
    """One earlier exchange of this session, oldest first."""

    role: Literal["user", "assistant"]
    text: str


class Hello(ProtocolModel):
    """Client → server: the first message on the socket; the server answers `welcome`."""

    type: Literal["hello"] = "hello"
    client: str
    version: str
    protocol: int = Field(default=PROTOCOL_VERSION, ge=1)
    platform: str
    screen: Screen
    capabilities: list[str] = Field(
        default_factory=lambda: ["click", "drag", "key", "scroll", "type"]
    )
    #: What the owner calls this computer (Settings › Device name, else its hostname).
    device_name: str | None = Field(default=None, max_length=DEVICE_NAME_MAX)


class TurnStart(ProtocolModel):
    """Client → server: the user asked something, with the frame the question is about.

    `origin` is "phone" when the turn came in as `remote.turn`; `remote_id` is then the phone's
    own turn id. Both default so a client that predates the phone app stays valid.
    """

    type: Literal["turn.start"] = "turn.start"
    id: str
    text: str
    frame: FrameDataURL | None = None
    active_window: ActiveWindow | None = None
    context: TurnContext = Field(default_factory=TurnContext)
    history: list[HistoryEntry] = Field(default_factory=list, max_length=HISTORY_MAX_ENTRIES)
    allow_actions: bool
    speak: bool = False
    origin: Literal["phone", "desktop"] = "desktop"
    remote_id: str | None = None


class ActionResult(ProtocolModel):
    """Client → server: what happened to one `action.request`, plus the screen afterwards."""

    type: Literal["action.result"] = "action.result"
    re: str
    ok: bool
    error: str | None = None
    frame: FrameDataURL
    active_window: ActiveWindow | None = None
    note: str | None = None


class Observe(ProtocolModel):
    """Client → server: may the observer note what changed on screen?"""

    type: Literal["observe"] = "observe"
    id: str
    frame: FrameDataURL
    previous: FrameDataURL | None = None
    active_window: ActiveWindow | None = None
    recent_notes: list[str] = Field(default_factory=list)
    summary: str = ""


class Summarize(ProtocolModel):
    """Client → server: compact these notes into a session summary."""

    type: Literal["summarize"] = "summarize"
    id: str
    notes: list[NoteEntry] = Field(default_factory=list)
    summary: str = ""


class TurnCancel(ProtocolModel):
    """Client → server: STOP; cancel the turn with this id."""

    type: Literal["turn.cancel"] = "turn.cancel"
    re: str


# -- Phone remote control: client → server (android-app-plan/02 §B) ---------------------------

RemoteMode = Literal["idle", "watching", "asking", "driving"]
ConfirmReason = Literal["irreversible", "local_rule", "step_limit"]
ResolvedBy = Literal["desktop", "phone", "timeout"]


class RemoteState(ProtocolModel):
    """Client → server: whether the PC allows its owner's phone in, and what the bee is doing."""

    type: Literal["remote.state"] = "remote.state"
    allowed: bool
    mode: RemoteMode = "idle"
    active_app: str | None = None


class ConfirmPending(ProtocolModel):
    """Client → server: a confirm card is open for this action; a phone may answer it."""

    type: Literal["confirm.pending"] = "confirm.pending"
    re: str
    text: str
    reason: ConfirmReason = "irreversible"


class ConfirmDone(ProtocolModel):
    """Client → server: the confirm card for this action closed, and who closed it."""

    type: Literal["confirm.done"] = "confirm.done"
    re: str
    ok: bool
    by: ResolvedBy


class AskPending(ProtocolModel):
    """Client → server: a `desktop.ask_user` question card is open; a phone may answer it."""

    type: Literal["ask.pending"] = "ask.pending"
    re: str
    question: str


class AskDone(ProtocolModel):
    """Client → server: the question card for this action closed, and who answered it."""

    type: Literal["ask.done"] = "ask.done"
    re: str
    by: ResolvedBy


class SnapshotResult(ProtocolModel):
    """Client → server: the screen a phone asked for, or `private` when it may not be shown."""

    type: Literal["snapshot.result"] = "snapshot.result"
    re: str
    frame: FrameDataURL | None = None
    private: bool = False
    active_window: ActiveWindow | None = None


class Ping(ProtocolModel):
    """Client → server: keep the session alive (every 30 s)."""

    type: Literal["ping"] = "ping"


class BeeInfo(ProtocolModel):
    """The Desktop bee the session runs as."""

    id: str
    name: str
    avatar_url: str | None = None


class WelcomeSettings(ProtocolModel):
    """Server settings the client needs for this session."""

    max_steps: int = Field(default=MAX_STEPS_DEFAULT, ge=MAX_STEPS_MIN, le=MAX_STEPS_MAX)
    observe_min_seconds: int = Field(default=OBSERVE_MIN_SECONDS_DEFAULT, ge=1)
    confirm_tools: list[str] = Field(default_factory=list)


class Welcome(ProtocolModel):
    """Server → client: the session is accepted."""

    type: Literal["welcome"] = "welcome"
    session: str
    bee: BeeInfo
    settings: WelcomeSettings


class TurnStatus(ProtocolModel):
    """Server → client: what the turn is doing now."""

    type: Literal["turn.status"] = "turn.status"
    re: str
    state: Literal["thinking", "acting", "waiting_user"]
    step: int = Field(default=0, ge=0)


class TurnDelta(ProtocolModel):
    """Server → client: one streamed piece of the reply text."""

    type: Literal["turn.delta"] = "turn.delta"
    re: str
    text: str


class ActionRequest(ProtocolModel):
    """Server → client: run one `desktop.*` tool locally and answer with `action.result`."""

    type: Literal["action.request"] = "action.request"
    id: str
    re: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    why: str | None = Field(default=None, max_length=WHY_MAX_LENGTH)
    needs_confirmation: bool = False


class TurnReply(ProtocolModel):
    """Server → client: the turn is over; `stopped` says why if it was not a plain answer."""

    type: Literal["turn.reply"] = "turn.reply"
    re: str
    text: str = ""
    stopped: Literal[
        "done", "step_cap", "budget", "cancelled", "client_timeout", "error"
    ] | None = None
    steps: int = Field(default=0, ge=0)
    audio_url: str | None = None


class ObservationNote(ProtocolModel):
    """One observation the server made from a frame."""

    text: str
    app: str | None = None
    activity: Literal[
        "coding", "reading", "writing", "meeting", "browsing", "media", "idle", "other"
    ]
    importance: int = Field(ge=1, le=3)
    tags: list[str] = Field(default_factory=list)


class ObserveResult(ProtocolModel):
    """Server → client: a note, or a reason the frame was not worth a note."""

    type: Literal["observe.result"] = "observe.result"
    re: str
    note: ObservationNote | None = None
    skip_reason: Literal["unchanged", "blocked"] | None = None


class SummarizeResult(ProtocolModel):
    """Server → client: the compacted summary."""

    type: Literal["summarize.result"] = "summarize.result"
    re: str
    summary: str


class ErrorMessage(ProtocolModel):
    """Server → client: something was refused. `code` is from ERROR_* or added by the server."""

    type: Literal["error"] = "error"
    re: str | None = None
    code: str
    message: str = ""
    retry_after: float | None = None


class Pong(ProtocolModel):
    """Server → client: the answer to `ping`."""

    type: Literal["pong"] = "pong"


# -- Phone remote control: server → client (android-app-plan/02 §B) ---------------------------


class RemoteTurn(ProtocolModel):
    """Server → client: the owner's phone asks something; run it like a typed turn."""

    type: Literal["remote.turn"] = "remote.turn"
    id: str
    text: str = Field(max_length=REMOTE_TURN_TEXT_MAX_LENGTH)
    allow_actions: bool = False
    speak: bool = False


class RemoteCancel(ProtocolModel):
    """Server → client: STOP from the phone, for this turn."""

    type: Literal["remote.cancel"] = "remote.cancel"
    re: str


class RemoteConfirm(ProtocolModel):
    """Server → client: the phone answered the confirm card of this action."""

    type: Literal["remote.confirm"] = "remote.confirm"
    re: str
    ok: bool


class RemoteAnswer(ProtocolModel):
    """Server → client: the phone answered the question card of this action."""

    type: Literal["remote.answer"] = "remote.answer"
    re: str
    text: str = Field(max_length=REMOTE_TURN_TEXT_MAX_LENGTH)


class RemoteSnapshot(ProtocolModel):
    """Server → client: the phone asks for one fresh frame; answer with `snapshot.result`."""

    type: Literal["remote.snapshot"] = "remote.snapshot"
    id: str


class RemoteWatch(ProtocolModel):
    """Server → client: the phone turns Watching on or off."""

    type: Literal["remote.watch"] = "remote.watch"
    on: bool


class RemoteAttached(ProtocolModel):
    """Server → client: how many of the owner's phones are watching this session (0 = none)."""

    type: Literal["remote.attached"] = "remote.attached"
    phones: int = Field(ge=0)


#: Longest notice title and text Biflok sends; the client shows them as a desktop notification.
NOTICE_TITLE_MAX = 200
NOTICE_TEXT_MAX = 2000


class Notice(ProtocolModel):
    """Server → client: a notification for this person (a reminder, a timer, a message).

    Biflok sends it when the person's notification channels route to Desktop Bee; the client
    shows it as a desktop notification. It asks for no answer.
    """

    type: Literal["notice"] = "notice"
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(default="", max_length=NOTICE_TITLE_MAX)
    text: str = Field(min_length=1, max_length=NOTICE_TEXT_MAX)


# -- Unions ---------------------------------------------------------------------------------

ClientMessage = Annotated[
    Union[
        Hello,
        TurnStart,
        ActionResult,
        Observe,
        Summarize,
        TurnCancel,
        Ping,
        RemoteState,
        ConfirmPending,
        ConfirmDone,
        AskPending,
        AskDone,
        SnapshotResult,
    ],
    Field(discriminator="type"),
]

ServerMessage = Annotated[
    Union[
        Welcome,
        TurnStatus,
        TurnDelta,
        ActionRequest,
        TurnReply,
        ObserveResult,
        SummarizeResult,
        ErrorMessage,
        Pong,
        RemoteTurn,
        RemoteCancel,
        RemoteConfirm,
        RemoteAnswer,
        RemoteSnapshot,
        RemoteWatch,
        RemoteAttached,
        Notice,
    ],
    Field(discriminator="type"),
]

AnyMessage = Annotated[
    Union[
        Hello,
        TurnStart,
        ActionResult,
        Observe,
        Summarize,
        TurnCancel,
        Ping,
        Welcome,
        TurnStatus,
        TurnDelta,
        ActionRequest,
        TurnReply,
        ObserveResult,
        SummarizeResult,
        ErrorMessage,
        Pong,
        RemoteState,
        ConfirmPending,
        ConfirmDone,
        AskPending,
        AskDone,
        SnapshotResult,
        RemoteTurn,
        RemoteCancel,
        RemoteConfirm,
        RemoteAnswer,
        RemoteSnapshot,
        RemoteWatch,
        RemoteAttached,
        Notice,
    ],
    Field(discriminator="type"),
]

CLIENT_MESSAGE_TYPES = (
    "hello",
    "turn.start",
    "action.result",
    "observe",
    "summarize",
    "turn.cancel",
    "ping",
    "remote.state",
    "confirm.pending",
    "confirm.done",
    "ask.pending",
    "ask.done",
    "snapshot.result",
)

SERVER_MESSAGE_TYPES = (
    "welcome",
    "turn.status",
    "turn.delta",
    "action.request",
    "turn.reply",
    "observe.result",
    "summarize.result",
    "error",
    "pong",
    "remote.turn",
    "remote.cancel",
    "remote.confirm",
    "remote.answer",
    "remote.snapshot",
    "remote.watch",
    "remote.attached",
    "notice",
)

class ClientEnvelope(RootModel[ClientMessage]):
    """One client message, parsed as a whole. Its errors never quote a payload (06 §6.5)."""

    model_config = ConfigDict(hide_input_in_errors=True)


class ServerEnvelope(RootModel[ServerMessage]):
    """One server message, parsed as a whole. Its errors never quote a payload (06 §6.5)."""

    model_config = ConfigDict(hide_input_in_errors=True)


class AnyEnvelope(RootModel[AnyMessage]):
    """One message of either direction, for fixtures and for logs (06 §6.5)."""

    model_config = ConfigDict(hide_input_in_errors=True)


_CLIENT_ADAPTER = TypeAdapter(ClientMessage)
_SERVER_ADAPTER = TypeAdapter(ServerMessage)


def parse_client_message(data: str | bytes) -> ClientMessage:
    """Validate one client message (raise `pydantic.ValidationError` when it is not valid)."""
    return ClientEnvelope.model_validate_json(data).root


def parse_server_message(data: str | bytes) -> ServerMessage:
    """Validate one server message."""
    return ServerEnvelope.model_validate_json(data).root


def parse_message(data: str | bytes) -> AnyMessage:
    """Validate a message of either direction, discriminated on `type`."""
    return AnyEnvelope.model_validate_json(data).root


def message_json_schema() -> dict[str, Any]:
    """The JSON schema of both directions, exactly as `protocol-fixtures/schema.json` holds it."""
    return {
        "protocol": PROTOCOL_VERSION,
        "client": _CLIENT_ADAPTER.json_schema(),
        "server": _SERVER_ADAPTER.json_schema(),
    }


__all__ = [
    "AskDone",
    "AskPending",
    "CAPABILITY_REMOTE",
    "ConfirmDone",
    "ConfirmPending",
    "ConfirmReason",
    "REMOTE_ACTION_RESULT_TIMEOUT_SECONDS",
    "REMOTE_CONFIRM_TIMEOUT_SECONDS",
    "REMOTE_TURN_TEXT_MAX_LENGTH",
    "RemoteAnswer",
    "RemoteAttached",
    "Notice",
    "NOTICE_TEXT_MAX",
    "NOTICE_TITLE_MAX",
    "RemoteCancel",
    "RemoteConfirm",
    "RemoteMode",
    "RemoteSnapshot",
    "RemoteState",
    "RemoteTurn",
    "RemoteWatch",
    "ResolvedBy",
    "SnapshotResult",
    "ACTION_RESULT_TIMEOUT_SECONDS",
    "ActionRequest",
    "ActionResult",
    "ActiveWindow",
    "AnyEnvelope",
    "AnyMessage",
    "BeeInfo",
    "CLIENT_MESSAGE_TYPES",
    "ClientEnvelope",
    "CLOSE_IDLE",
    "CLOSE_MESSAGE_TOO_BIG",
    "CLOSE_POLICY_VIOLATION",
    "CLOSE_PROTOCOL_ERROR",
    "CLOSE_TRY_AGAIN_LATER",
    "ClientMessage",
    "DESKTOP_TOOLS",
    "ERROR_BAD_FRAME",
    "ERROR_BUSY",
    "ERROR_PROTOCOL",
    "ERROR_RATE_LIMITED",
    "ErrorMessage",
    "FRAME_HEIGHT",
    "FRAME_MAX_BYTES",
    "FRAME_MAX_HEIGHT",
    "FRAME_MAX_WIDTH",
    "FRAME_WIDTH",
    "FrameDataURL",
    "HISTORY_MAX_ENTRIES",
    "Hello",
    "HistoryEntry",
    "IDLE_TIMEOUT_SECONDS",
    "Letterbox",
    "MAX_STEPS_DEFAULT",
    "MAX_STEPS_MAX",
    "MAX_STEPS_MIN",
    "MESSAGE_MAX_BYTES",
    "NoteEntry",
    "OBSERVATIONS_PER_MINUTE",
    "OBSERVATIONS_PER_MINUTE_CLIENT",
    "OBSERVE_MIN_SECONDS_DEFAULT",
    "ObservationNote",
    "Observe",
    "ObserveResult",
    "PING_INTERVAL_SECONDS",
    "PROTOCOL_VERSION",
    "Ping",
    "Pong",
    "ProtocolModel",
    "SERVER_MESSAGE_TYPES",
    "ServerEnvelope",
    "SOCKETS_PER_TOKEN",
    "Screen",
    "ServerMessage",
    "Summarize",
    "SummarizeResult",
    "TYPE_TEXT_MAX_LENGTH",
    "TURNS_IN_FLIGHT",
    "TurnCancel",
    "TurnContext",
    "TurnDelta",
    "TurnReply",
    "TurnStart",
    "TurnStatus",
    "WHY_MAX_LENGTH",
    "Welcome",
    "WelcomeSettings",
    "frame_pixel_size",
    "message_json_schema",
    "parse_client_message",
    "parse_message",
    "parse_server_message",
    "validate_frame_data_url",
]
