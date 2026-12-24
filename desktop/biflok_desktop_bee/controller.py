"""The SessionController: four modes, one turn at a time, and the kill switch (01, 04 §4.4, 06).

It ties the five things a session needs together — the `Platform` (screen and input), the
`BiflokClient` (one `/v1/desktop` socket), the `SafetyGate` and `InputController` that decide and
perform actions, and the local note store — and it implements 01's four modes:

============  =====================================================================
**Idle**      nothing runs: no capture turn, no observer, no actions.
**Watching**  1 fps frames and the optional observer write notes; actions are refused.
**Asking**    a question is in flight with "Let it drive" off; the bee may look, not act.
**Driving**   a turn is in flight with "Let it drive" on: actions run, gate first.
============  =====================================================================

Watching overlaps Asking and Driving (01 "Modes"), so `state.watching` stays true across a turn
while `state.mode` moves to `asking` or `driving` and back.

**A turn** (`ask`) sends `turn.start` with the frame, the notes context (`context.py`), the
session history and `allow_actions`; streams `turn.delta` text into the overlay; answers every
`action.request` by running the safety gate, then the input module, then waiting for the screen
to settle, then sending `action.result` with the fresh frame; and afterwards, if the turn really
drove the desktop, writes one `source="task"` note (05 §5.2).

**The kill switch** (`stop`, 06 §6.1) is one path for all three triggers — the overlay's STOP
button, the tray's Stop item and the `stop` global hotkey. It cancels the turn, releases every
pressed key and button, refuses every later action *of that turn* (the gate sees
`cancelled=True`), and shows "Stopped".

**The observer is optional and late.** DB-19 owns `observer.py`; this module never imports it, and
takes whatever object implements `start/stop/pause/resume/paused/observe_now/note_task_turn` (the
`Observer` protocol below). With none injected, nothing observes and the task note is written
here; with one, the observer's `note_task_turn` writes it. `app.py` is where a late import can
happen, with its own "observer unavailable" fallback.

**The private window (06 §6.3).** The blocklist is evaluated against the focused window every
time a frame is about to leave the machine (`ask`'s `turn.start`, every `action.result`) and every
time the gate decides, so a KeePassXC/1Password/bitwarden/pinentry/polkit window or a private
browsing window means: the capture pipeline is told to stop reading pixels (`Capture.set_private`),
the frame that leaves is `capture.private_frame()`'s placeholder and never the real screen, and the
overlay says `PRIVATE_WINDOW_TEXT`. The gate already refuses to act there (`safety.py`).

**Focus, frames and secrets.** No frame, note text or typed text is ever logged from here
(06 §6.5): the log lines carry tool names, counts and exception *types*, and an action's error
text reaching Biflok is a fixed sentence, never the text that was typed.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import logging
import os
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from . import protocol
from .client import BiflokClient, BiflokError, TurnBusyError, TurnResult
from .config import debug_frames_dir
from .context import assemble_context, empty_context
from .input import InputController, InputError
from .launcher import LaunchError, Opened, is_url, launch
from .layout import dead_keys
from .notes import SOURCE_TASK, NotesError, NotesStore
from .platform.base import Frame, FrameMeta, Platform, Rect, WindowInfo
from .remote_confirm import RemoteAnswers
from .safety import (
    OPEN_TOOLS,
    POINT_TOOLS,
    TEXT_TOOLS,
    ActionContext,
    Decision,
    SafetyGate,
    is_own_window,
)
from .snapshot import take_snapshot

if TYPE_CHECKING:  # pragma: no cover - type only
    from .config import Config

log = logging.getLogger(__name__)

#: 04 §4.5: "Pause 15 min".
#: How long a drive turn waits after handing the keyboard back, for KWin's focus report.
REFOCUS_SETTLE_SECONDS = 0.3

PAUSE_MINUTES = 15

#: How long `start()` waits for the first session before it shows the error state.
CONNECT_TIMEOUT_SECONDS = 10.0

#: 04 §4.5: the confirmation card denies itself after this long.
CONFIRM_TIMEOUT_SECONDS = 60.0

#: The exact word the overlay shows when STOP ran (06 §6.1).
STOPPED_TEXT = "Stopped"

#: What `action.result` carries when the user said no: the exact string the server matches on.
#: 02: "a declined action returns `ok:false, note:"user declined"`"; `server/biflok/desktop/
#: sessions.py` counts it as `declined` and `tools.py` fingerprints it so the model cannot retry
#: the same call. It goes in `note`; `error` is for real failures only.
DECLINED_NOTE = "user declined"

#: What the overlay says when the user said no. Fixed text: it travels through the transcript.
DECLINED_REASON = "the user declined the action"

#: What `desktop.ask_user` answers when the user cancels the question card (02's tool table:
#: "the answer comes back as the result note").
ASK_CANCELLED_NOTE = "user cancelled"

#: What it answers when nobody answers the question card in time.
ASK_TIMEOUT_NOTE = "the user did not answer"

#: How long the question card waits for an answer before it answers `ASK_TIMEOUT_NOTE`.
#: Below the server's action window (`protocol.ACTION_RESULT_TIMEOUT_SECONDS`, 30 s): a longer
#: wait would let the turn end on a timeout while the card was still up, and the answer would be
#: dropped with nothing to tell the user.
ASK_TIMEOUT_SECONDS = 20.0

#: What a `desktop.ask_user` answers when there is no question card to ask with (fail closed).
ASK_UNAVAILABLE_REASON = "this build has no question card, so the question was not asked"

#: What the overlay says in that case: fixed text, so no answer is ever invented.
NO_ASKER_REASON = "this build has no question card, so Desktop Bee cannot ask you anything"

#: How much of the question the overlay's transcript line carries (the card shows all of it).
QUESTION_MAX_CHARS = 200

#: 06 §6.3: the overlay's notice while a blocklisted window is focused.
PRIVATE_WINDOW_TEXT = "Private window — Desktop Bee is not looking"

#: What a `desktop.look`-style refusal says when the screen changed under a confirmation card.
CHANGED_REASON = "the screen changed while the confirmation card was up"

#: 02's tool that asks the person a question in the overlay.
ASK_USER_TOOL = "desktop.ask_user"

#: What an action result says when there is no confirmation card to ask with (fail closed).
NO_CONFIRMER_REASON = "this build has no confirmation card, so the action was refused"

#: What a turn answers while nothing is configured, in the overlay's own words.
NO_CONNECTION_TEXT = (
    "Not connected to Biflok yet: set the Biflok URL and token in Settings (DB-21)."
)

#: Biflok allows one turn at a time (02, `TURNS_IN_FLIGHT`), so the second question is refused.
BUSY_TEXT = "One request at a time: Desktop Bee is still working on the last one."

#: The settle window after an action, mirroring `capture.py`'s 04 §4.3 constants. They are
#: repeated rather than imported because `capture.py` imports GStreamer at module import, and the
#: fake platform (`--fake-platform`, tests) must not need GStreamer.
SETTLE_MIN_SECONDS = 0.3
SETTLE_MAX_SECONDS = 1.5
SETTLE_HAMMING = 2
SETTLE_POLL_SECONDS = 0.05

#: A turn's first frame should be at most this old; otherwise wait up to the second figure
#: (at the turn's 2 fps) for a newer one.
FRESH_FRAME_AGE_SECONDS = 1.0
FRESH_FRAME_WAIT_SECONDS = 1.2

#: An action's result frame older than this means capture has stopped; the model is told, so it
#: does not take the old picture for an action that did nothing and try again and again.
STALE_FRAME_SECONDS = 5.0
STALE_FRAME_NOTE = (
    "The picture is {age:.0f} s old: screen capture is stuck, so it does not show what this "
    "action did. Stop acting and tell the user."
)

#: How long `desktop.open` waits for the new window before the result's frame is taken.
OPEN_SETTLE_SECONDS = 2.0
#: After `desktop.open`, how many more times (one settle apart) to look for the window.
OPEN_FORWARD_TRIES = 3

#: Longest a `desktop.wait` may wait (02's tool table: 0.5–5 s).
WAIT_MIN_SECONDS = 0.5
WAIT_MAX_SECONDS = 5.0

#: Caps for what goes into a task note (05 §5.2) and an action line.
TASK_NOTE_MAX_CHARS = 200
REPLY_FIRST_LINE_MAX = 120
ACTION_TEXT_MAX_CHARS = 40


# -- Values ---------------------------------------------------------------------------------


class Mode(StrEnum):
    """01's four modes."""

    IDLE = "idle"
    WATCHING = "watching"
    ASKING = "asking"
    DRIVING = "driving"


@dataclass(frozen=True, slots=True)
class ControllerState:
    """Everything the overlay and the tray draw, in one immutable snapshot.

    `mode` is the activity (01's four modes); `watching` stays true across a turn so the watch
    toggle and the eye icon do not flicker while the bee answers a question. `paused` is the
    user's own "Pause 15 min"; `notes_paused` is wider — the observer also pauses itself while a
    driving turn runs (01 "Modes"), on a screen lock and when notes are paused — so it must never
    be what hides the STOP button.
    """

    mode: Mode = Mode.IDLE
    watching: bool = False
    paused: bool = False
    allow_actions: bool = False
    connected: bool = False
    busy: bool = False
    error: str | None = None
    last_note_at: str | None = None
    notes_paused: bool = False


@dataclass(frozen=True, slots=True)
class ActionPrompt:
    """One confirmation the card shows (04 §4.5): what, why, and where to look.

    `frame_jpeg` is the frame the action was requested against, so the card can show a zoomed
    crop of the target (04 §4.5); it is never logged or stored (06 §6.5).
    """

    tool: str
    detail: str
    why: str = ""
    x: float | None = None
    y: float | None = None
    frame_jpeg: bytes | None = None
    timeout_seconds: float = CONFIRM_TIMEOUT_SECONDS


@dataclass(frozen=True, slots=True)
class AskAnswer:
    """What a question card came back with (02's `desktop.ask_user`).

    `text` is what the person typed and pressed Send on; None means there is no answer, and
    `timed_out` says whether the card gave up by itself or the person pressed Cancel. The answer
    travels to Biflok as the `action.result`'s `note`, so nothing but the text itself is added.
    """

    text: str | None = None
    timed_out: bool = False

    @property
    def cancelled(self) -> bool:
        """True when there is no answer at all (Sent nothing, cancelled, or timed out)."""
        return self.text is None


# -- Protocols: what the controller needs from its surroundings ------------------------------


class View(Protocol):
    """The overlay, as the controller uses it (`ui/overlay.py` implements all of this)."""

    def set_state(self, state: ControllerState) -> None: ...

    def add_entry(self, role: str, text: str) -> None: ...

    def begin_reply(self) -> None: ...

    def append_reply(self, text: str) -> None: ...

    def end_reply(self, text: str) -> None: ...

    def set_action(self, line: str | None) -> None: ...

    def notice(self, text: str) -> None: ...

    def set_busy(self, busy: bool) -> None: ...

    def focus_input(self) -> None: ...

    def clear_transcript(self) -> None: ...

    def toggle(self) -> None: ...


class TrayLike(Protocol):
    """The tray, as the controller uses it (`ui/tray.py` implements this)."""

    def set_state(self, state: ControllerState) -> None: ...


class Confirmer(Protocol):
    """The confirmation card's awaitable form (`ui/confirm.py` implements this)."""

    def confirm(self, prompt: ActionPrompt) -> Awaitable[bool]: ...


class Asker(Protocol):
    """The question card's awaitable form (`ui/overlay.py`'s `AskCard` implements this)."""

    def ask(self, question: str) -> Awaitable[AskAnswer]: ...


class Observer(Protocol):
    """DB-19's observer, as DB-20 wires it. Every hook may be sync or async.

    The controller never imports `observer.py`: it is injected, so DB-19 can land after DB-20 and
    this module still works with nothing observing.
    """

    def start(self) -> Any: ...

    def stop(self) -> Any: ...

    def pause(self) -> Any: ...

    def resume(self) -> Any: ...

    def paused(self) -> bool: ...

    def observe_now(self) -> Any: ...

    def note_task_turn(self, request: str, reply: str) -> Any: ...


class NullView:
    """A view that shows nothing: the controller is usable with no widgets at all."""

    def set_state(self, state: ControllerState) -> None:
        """Ignore a state change."""

    def add_entry(self, role: str, text: str) -> None:
        """Ignore a transcript line."""

    def begin_reply(self) -> None:
        """Ignore the start of a reply."""

    def append_reply(self, text: str) -> None:
        """Ignore a streamed chunk."""

    def end_reply(self, text: str) -> None:
        """Ignore the end of a reply."""

    def set_action(self, line: str | None) -> None:
        """Ignore the action line."""

    def notice(self, text: str) -> None:
        """Ignore a notice."""

    def set_busy(self, busy: bool) -> None:
        """Ignore the busy flag."""

    def focus_input(self) -> None:
        """Nothing to focus."""

    def clear_transcript(self) -> None:
        """Nothing to clear."""

    def toggle(self) -> None:
        """Nothing to show."""


# -- Small pure helpers ---------------------------------------------------------------------


_NO_TURN_TRACKING = object()

#: Why an action request for a finished turn is refused.
STALE_TURN_REASON = "that turn is over"


def _confirm_reason(request: protocol.ActionRequest, decision: Any) -> str:
    """Why a shared card asks (02 §B `confirm.pending.reason`)."""
    if getattr(decision, "step_prompt", False):
        return "step_limit"
    if getattr(request, "needs_confirmation", False):
        return "irreversible"
    return "local_rule"


def frame_data_url(frame: Frame | None) -> str | None:
    """A frame as the `data:image/jpeg;base64,…` string the protocol carries (02), or None.

    A frame over the protocol's 1.5 MiB limit is dropped rather than sent: `turn.start` and
    `action.result` both accept no frame, and a validation error would end the turn.
    """
    if frame is None:
        return None
    if len(frame.jpeg) > protocol.FRAME_MAX_BYTES:
        log.warning("dropping a frame of %s bytes: over the protocol limit", len(frame.jpeg))
        return None
    return "data:image/jpeg;base64," + base64.b64encode(frame.jpeg).decode("ascii")


def private_frame(meta: FrameMeta, *, timestamp: float) -> Frame | None:
    """06 §6.3's placeholder frame, drawn by `capture.py`; None when it cannot be drawn here.

    The import is late on purpose: `capture.py` imports GStreamer at import time, and a build
    where that is missing must still be able to refuse to send the real screen. None means "there
    is no frame to send", which is the safe direction — sending the real one never is.
    """
    try:
        from .capture import private_frame as draw_placeholder
    except Exception as error:  # noqa: BLE001 - GStreamer, numpy or Pillow missing here
        log.warning(
            "the private-window placeholder cannot be drawn (%s); sending no frame",
            type(error).__name__,
        )
        return None
    try:
        return draw_placeholder(meta, timestamp=timestamp)
    except Exception as error:  # noqa: BLE001 - as above, but after the import worked
        log.warning(
            "the private-window placeholder failed (%s); sending no frame", type(error).__name__
        )
        return None


def _window_is(window: WindowInfo, names: Sequence[str]) -> bool:
    """Whether the window's class names one of the program's window names."""
    app = (window.app or "").strip().lower()
    if not app:
        return False
    wanted = {name.lower() for name in names}
    return app in wanted or app.rsplit(".", 1)[-1] in wanted


#: How many debug frames `debug-frames/` keeps; the oldest go first.
DEBUG_FRAMES_KEPT = 400
#: While debug frames are on, the capture's newest frame is also kept this often.
DEBUG_SAMPLE_SECONDS = 30.0


def with_home(text: str) -> str:
    """A local address with the real home folder, for a browser does not know `~`."""
    if not text.startswith("file://~/"):
        return text
    return (Path.home() / text.removeprefix("file://~/")).as_uri()


def save_debug_frame(frame: Frame, kind: str) -> Path:
    """Write one frame as `<local time>-<kind>.jpg` under the data directory (mode 600)."""
    folder = debug_frames_dir()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"{time.time() % 1:.3f}"[1:]
    path = folder / f"{stamp}-{kind}.jpg"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(frame.jpeg)
    kept = sorted(folder.glob("*.jpg"))
    for old in kept[:-DEBUG_FRAMES_KEPT]:
        old.unlink(missing_ok=True)
    return path


def describe_action(request: object) -> str:
    """One line for the overlay's action line, the way 04 §4.5 writes it.

    `→ click (640,360): Open Downloads`, `→ key ctrl+t: new tab`, `→ type "Hello…": greeting`.
    The typed text is shortened; the line is meant to be read by the person who asked for it.
    """
    tool = str(getattr(request, "tool", "") or "")
    arguments = getattr(request, "args", None) or {}
    verb = tool.removeprefix("desktop.")
    parts = [f"→ {verb}"]
    pairs = POINT_TOOLS.get(tool, ())
    if pairs:
        first = _point_of(arguments, *pairs[0])
        if first is not None:
            parts.append(f" ({first[0]:.0f},{first[1]:.0f})")
    if tool == "desktop.drag":
        second = _point_of(arguments, "x2", "y2")
        if second is not None:
            parts.append(f" → ({second[0]:.0f},{second[1]:.0f})")
    keys = arguments.get("keys")
    if isinstance(keys, str) and keys.strip():
        parts.append(f" {keys.strip()}")
    text = arguments.get("text")
    if isinstance(text, str) and text:
        parts.append(f' "{_one_line(text, ACTION_TEXT_MAX_CHARS)}"')
    line = "".join(parts)
    why = getattr(request, "why", None)
    if isinstance(why, str) and why.strip():
        return f"{line}: {_one_line(why, protocol.WHY_MAX_LENGTH)}"
    return line


def task_note_text(request: str, reply: str) -> str:
    """The one note a driving turn leaves behind (05 §5.2): `Did: <request> → <first line>`."""
    text = f"Did: {_one_line(request, TASK_NOTE_MAX_CHARS)}"
    first = _one_line(reply, REPLY_FIRST_LINE_MAX)
    return f"{text} → {first}" if first else text


async def settle_frame(
    platform: Platform | None,
    *,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    min_wait: float = SETTLE_MIN_SECONDS,
    max_wait: float = SETTLE_MAX_SECONDS,
    threshold: int = SETTLE_HAMMING,
) -> Frame | None:
    """Wait for the screen to stop changing after an action, then return the newest frame.

    01's turn flow, step 6: two consecutive frames within `threshold` bits of each other and at
    least `min_wait` elapsed, or `max_wait`, whichever comes first. Both frames must be captured
    after the action: the poll is faster than capture, so it mostly sees the same frame again,
    and taking that for a still screen would answer with the picture from before the action.
    """
    if platform is None:
        return None
    started = clock()
    newest = platform.latest_frame()
    seen = None if newest is None else newest.timestamp
    previous: Frame | None = None  # the newest frame captured after the action
    still = False
    while True:
        await sleep(SETTLE_POLL_SECONDS)
        current = platform.latest_frame()
        elapsed = clock() - started
        if current is not None and current.timestamp != seen:
            still = (
                previous is not None
                and (previous.dhash ^ current.dhash).bit_count() <= threshold
            )
            seen, previous = current.timestamp, current
        if (still and elapsed >= min_wait) or elapsed >= max_wait:
            return current


class NoFrameError(RuntimeError):
    """There is no frame to answer an action with, so the turn cannot be answered at all."""


# -- The controller -------------------------------------------------------------------------


class SessionController:
    """The four modes, the turn loop's client half, and the kill switch (01, 04 §4.4, 06 §6.1)."""

    def __init__(
        self,
        *,
        platform: Platform | None = None,
        client: BiflokClient | None = None,
        client_factory: Callable[[], BiflokClient] | None = None,
        store: NotesStore | None = None,
        safety: SafetyGate | None = None,
        input_controller: InputController | None = None,
        view: View | None = None,
        tray: TrayLike | None = None,
        confirmer: Confirmer | None = None,
        asker: Asker | None = None,
        observer: Observer | None = None,
        capture: Any = None,
        config: Config | None = None,
        use_notes: bool = True,
        speak: bool = False,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        connect_timeout: float = CONNECT_TIMEOUT_SECONDS,
        confirm_timeout: float = CONFIRM_TIMEOUT_SECONDS,
    ) -> None:
        self._platform = platform
        self._client = client
        self._client_factory = client_factory
        self._store = store
        self._safety = SafetyGate(config=config) if safety is None else safety
        self._input = (
            InputController(platform, sleep=sleep, dead_keys=dead_keys)
            if input_controller is None and platform is not None
            else input_controller
        )
        self._view: View = view if view is not None else NullView()
        self._tray = tray
        self._confirmer = confirmer
        self._asker = asker
        self._observer = observer
        self._capture = capture
        self._use_notes = bool(use_notes)
        self._speak = bool(speak)
        self._sleep = sleep
        self._clock = clock
        self._connect_timeout = float(connect_timeout)
        self._confirm_timeout = float(confirm_timeout)

        self._mode = Mode.IDLE
        self._watching = False
        self._paused = False
        self._allow_actions = False  # 06 §6.1: off every session until the user turns it on
        self._busy = False
        self._error: str | None = None
        self._screen_locked = False
        self._closed = False
        #: None until the blocklist has been asked once; then True/False for 06 §6.3.
        self._private_window: bool | None = None

        self._turn_cancelled = False
        self._stopped_shown = False
        self._actions_this_turn = 0
        self._opened_this_turn: dict[str, Opened] = {}
        self._typed_this_turn = False
        self._step_prompted = False
        self._reply_text = ""
        self._history: list[protocol.HistoryEntry] = []
        self._pause_handle: asyncio.TimerHandle | None = None
        self._hotkeys_bound = False

        #: Set by `app.py`: the app's own clean-quit path. The controller must not quit Qt.
        self.on_quit: Callable[[], None] | None = None

        # -- The owner's phone (android-app-plan/04) --------------------------------------
        #: Settings › "Save debug frames": every frame that leaves the machine is also written to
        #: the data directory, so what the model and the phone saw can be checked afterwards.
        self._debug_frames = bool(config.debug_save_frames) if config is not None else False
        self._remote_allowed = bool(config.remote_allowed) if config is not None else False
        self._remote_may_drive = bool(config.remote_may_drive) if config is not None else True
        #: How many of the owner's phones are watching this session (`remote.attached`).
        self._phones = 0
        #: Per turn: where it came from, and "Let it drive" for this turn only.
        self._turn_origin = "desktop"
        self._turn_allow: bool | None = None
        self._remote_turn_id: str | None = None
        self._remote_state_sent: tuple[Any, ...] | None = None
        self._remote = RemoteAnswers(self._send_remote)
        self._bind_client(client)

    # -- State -------------------------------------------------------------------------

    @property
    def state(self) -> ControllerState:
        """The snapshot the overlay and the tray draw right now."""
        return ControllerState(
            mode=self._mode,
            watching=self._watching,
            paused=self._paused,
            allow_actions=self._allow_actions,
            connected=bool(self._client is not None and self._client.connected),
            busy=self._busy,
            error=self._error,
            last_note_at=self._last_note_at(),
            notes_paused=self._paused or self._observer_paused(),
        )

    @property
    def mode(self) -> Mode:
        """01's current mode."""
        return self._mode

    @property
    def allow_actions(self) -> bool:
        """Whether "Let it drive" is on (06 §6.1: off until the user turns it on)."""
        return self._allow_actions

    @property
    def watching(self) -> bool:
        """Whether the app is watching, across any turn in flight."""
        return self._watching

    @property
    def paused(self) -> bool:
        """Whether the user paused Desktop Bee."""
        return self._paused

    @property
    def busy(self) -> bool:
        """Whether a turn is in flight."""
        return self._busy

    def clear_chat(self) -> bool:
        """Start a new chat: empty the overlay and forget the history the next turn carries.

        Refused while a turn runs (its reply would land in the new chat); STOP first. Notes,
        watching and the Biflok session are untouched.
        """
        if self._busy:
            self._view.notice("A turn is still running: press STOP first, then Clear.")
            return False
        self._history.clear()
        clear = getattr(self._view, "clear_transcript", None)
        if callable(clear):
            clear()
        return True

    @property
    def error(self) -> str | None:
        """The connection problem to show, if any."""
        return self._error

    @property
    def input(self) -> InputController | None:
        """The input controller, so a caller can inspect or release what is held."""
        return self._input

    @property
    def view(self) -> View:
        """The view the controller drives: the overlay, or a null view."""
        return self._view

    def bind_view(self, view: View | None) -> None:
        """Use `view` (the overlay) from now on."""
        self._view = view if view is not None else NullView()
        self._notify_state()

    def bind_tray(self, tray: TrayLike | None) -> None:
        """Use `tray` from now on: it gets our state, and we connect its signals."""
        self._tray = tray
        if tray is not None:
            self._connect_tray(tray)
        self._notify_state()

    def bind_confirmer(self, confirmer: Confirmer | None) -> None:
        """Use `confirmer` (the overlay's card) for actions that need an answer."""
        self._confirmer = confirmer

    def bind_asker(self, asker: Asker | None) -> None:
        """Use `asker` (the overlay's question card) for `desktop.ask_user`."""
        self._asker = asker

    def bind_hotkeys(self) -> None:
        """Connect the platform's global shortcuts (04 §4.2.5, DB-15)."""
        if self._platform is None or self._hotkeys_bound:
            return
        self._platform.hotkey_activated.connect(self._on_hotkey)
        self._platform.hotkey_deactivated.connect(self._on_hotkey_released)
        self._hotkeys_bound = True

    def _connect_tray(self, tray: object) -> None:
        """Connect 04 §4.5's menu signals to this controller, once per tray object."""
        bindings = (
            ("open_requested", self.show_overlay),
            ("toggle_requested", self.toggle_overlay),
            ("ask_requested", self.open_ask),
            ("watch_requested", self.toggle_watching),
            ("pause_requested", self.toggle_pause),
            ("stop_requested", self.request_stop),
            ("notes_requested", self.open_notes),
            ("settings_requested", self.open_settings),
            ("reconnect_requested", self.request_reconnect),
            ("quit_requested", self.request_quit),
        )
        for name, slot in bindings:
            signal = getattr(tray, name, None)
            if signal is None:
                log.debug("tray has no %s signal; skipping", name)
                continue
            signal.connect(slot)

    def _notify_state(self) -> None:
        """Push the current state to the overlay and the tray; a closed widget must not raise."""
        self._push_remote_state()
        state = self.state
        for listener in (self._view, self._tray):
            if listener is None:
                continue
            try:
                listener.set_state(state)
            except Exception as error:  # noqa: BLE001 - a dead widget must not stop a turn
                log.warning("showing the state failed (%s)", type(error).__name__)

    def _last_note_at(self) -> str | None:
        """The newest note's timestamp, for the tray's tooltip (04 §4.5)."""
        if self._store is None:
            return None
        try:
            newest = self._store.notes(limit=1, newest_first=True)
        except Exception:  # noqa: BLE001 - a closed store is not a state change
            return None
        return newest[0].at if newest else None

    # -- Lifecycle ---------------------------------------------------------------------

    async def start(self) -> None:
        """Connect to Biflok (if configured) and start listening to the hotkeys."""
        self.bind_hotkeys()
        self._sync_debug_sampler()
        if self._client is None:
            self._error = NO_CONNECTION_TEXT
            self._view.notice(NO_CONNECTION_TEXT)
            log.info("no Biflok client: the app runs without a session")
            self._notify_state()
            return
        await self._connect()

    async def _connect(self) -> bool:
        """Start the client's supervisor and wait for the first session."""
        client = self._client
        if client is None:
            return False
        try:
            await client.start()
            await client.wait_connected(self._connect_timeout)
        except (BiflokError, OSError) as error:
            self._error = f"cannot reach Biflok ({type(error).__name__})"
            log.warning("no session to Biflok: %s", self._error)
            self._view.notice(f"Not connected: {self._error}.")
            self._notify_state()
            return False
        self._error = None
        self._notify_state()
        return True

    async def reconnect(self) -> None:
        """Tray "Reconnect": open a fresh session (04 §4.4, 04 §4.5).

        With a `client_factory` the old socket is closed and a new client is built; without one
        an open session is left alone and a dropped one is handed back to the client's own
        supervisor, which is already retrying with the plan's backoff.
        """
        if self._client is None:
            self._error = NO_CONNECTION_TEXT
            self._view.notice(NO_CONNECTION_TEXT)
            self._notify_state()
            return
        self._view.notice("Reconnecting to Biflok…")
        if self._client_factory is not None:
            try:
                await self._client.close()
                self._client = self._client_factory()
                self._bind_client(self._client)
            except BiflokError as error:
                self._error = f"cannot reach Biflok ({type(error).__name__})"
                log.warning("reconnect failed: %s", self._error)
                self._notify_state()
                return
        elif self._client.connected:
            self._view.notice("The session to Biflok is already open.")
            return
        await self._connect()

    async def close(self) -> None:
        """Quit cleanly: stop watching, let go of every key, end the session."""
        if self._closed:
            return
        self._closed = True
        self._cancel_pause()
        if self._watching:
            self._watching = False
            self._observer_hook("stop")
            self._end_session()
        if self._input is not None:
            try:
                await self._input.release_all()
            except Exception as error:  # noqa: BLE001 - quitting must not fail on a dead portal
                log.warning("releasing the pressed keys failed (%s)", type(error).__name__)
        if self._client is not None:
            try:
                await self._client.close()
            except Exception as error:  # noqa: BLE001 - as above
                log.warning("closing the session failed (%s)", type(error).__name__)
        self._mode = Mode.IDLE
        self._notify_state()

    # -- Modes -------------------------------------------------------------------------

    def set_allow_actions(self, allow: bool) -> None:
        """The overlay's "Let it drive" toggle (06 §6.1)."""
        wanted = bool(allow)
        if wanted == self._allow_actions:
            return
        self._allow_actions = wanted
        log.info("Let it drive is now %s", "on" if wanted else "off")
        self._refresh_mode()
        self._notify_state()

    def set_watching(self, watching: bool) -> None:
        """Tray/overlay watch toggle."""
        if watching:
            self.start_watching()
        else:
            self.stop_watching()

    def toggle_watching(self) -> None:
        """Start watching, or stop if already watching."""
        self.set_watching(not self._watching)

    def start_watching(self) -> None:
        """Watch the screen: frames keep coming and the observer writes notes (01 Modes)."""
        if self._closed or self._watching:
            return
        self._watching = True
        self._ensure_session()
        self._observer_hook("start")
        self._refresh_mode()
        self._notify_state()

    def stop_watching(self) -> None:
        """Stop watching and close the note session."""
        if not self._watching:
            return
        self._watching = False
        self._observer_hook("stop")
        self._end_session()
        self._refresh_mode()
        self._notify_state()

    def pause(self, minutes: float = PAUSE_MINUTES) -> None:
        """Pause notes and actions for `minutes` (04 §4.5 "Pause 15 min"; 06 §6.2 item 1)."""
        self._paused = True
        self._observer_hook("pause")
        self._cancel_pause()
        loop = self._loop()
        if loop is not None and minutes > 0:
            self._pause_handle = loop.call_later(float(minutes) * 60.0, self.resume)
        self._notify_state()

    def resume(self) -> None:
        """Undo `pause` (also what the 15-minute timer calls)."""
        self._cancel_pause()
        if not self._paused:
            return
        self._paused = False
        if not self._busy:
            # During a driving turn the observer stays paused (01 "Modes"); `_end_turn` resumes.
            self._observer_hook("resume")
        self._notify_state()

    def toggle_pause(self) -> None:
        """Tray "Pause 15 min" / "Resume"."""
        if self._paused:
            self.resume()
        else:
            self.pause()

    @property
    def pause_deadline(self) -> float | None:
        """When the pause ends, on the event loop's clock, or None."""
        if self._pause_handle is None:
            return None
        return self._pause_handle.when()  # type: ignore[attr-defined]

    def set_screen_locked(self, locked: bool) -> None:
        """The screen locked or unlocked: no action while locked (05 §5.2, 06 §6.2 item 1)."""
        self._screen_locked = bool(locked)
        # The observer must stop looking too, not only the gate stop acting: 05 §5.2 pauses notes
        # while the screen is locked. It takes a callable, so one assignment covers every later
        # change without the controller reaching into the observer again.
        source = getattr(self._observer, "screen_lock", None)
        if source is None and self._observer is not None:
            try:
                self._observer.screen_lock = lambda: self._screen_locked
            except AttributeError:  # an observer that does not take one simply keeps its own
                pass
        self._notify_state()

    def _refresh_mode(self) -> None:
        """Recompute 01's mode from what is running, without notifying."""
        if self._busy:
            mode = Mode.DRIVING if self._drive else Mode.ASKING
        elif self._watching:
            mode = Mode.WATCHING
        else:
            mode = Mode.IDLE
        if mode != self._mode:
            self._mode = mode
            self._notify_state()

    # -- The private window (06 §6.3) ---------------------------------------------------

    def private_window(self) -> bool:
        """Whether a blocklisted window is focused right now, asked of the platform (06 §6.3)."""
        return self._refresh_privacy()

    def _refresh_privacy(self) -> bool:
        """Evaluate 06 §6.3's blocklist and act on it; return True while the window is private.

        Three of 06 §6.3's four promises hang off this: the capture pipeline is told to store the
        placeholder instead of the screen (so nothing private reaches the ring, the observer or a
        later frame), the overlay says `PRIVATE_WINDOW_TEXT`, and — because the frame the client
        sends is `_frame_for_client()`'s — the pixels of that window never leave the machine. The
        fourth, refusing to act there, is `safety.py`'s.
        """
        private = self._private_window_now()
        if private != self._private_window:
            self._private_window = private
            self._set_capture_private(private)
            if private:
                log.info("a blocklisted window is focused: the screen is hidden (06 §6.3)")
                self._view.notice(PRIVATE_WINDOW_TEXT)
            else:
                log.info("the blocklisted window is gone: the screen is visible again")
        return private

    def _private_window_now(self) -> bool:
        """The blocklist's answer for the focused window, failing closed."""
        check = getattr(self._safety, "is_private", None)
        if not callable(check):
            return False
        try:
            return bool(check(self._window_info()))
        except Exception as error:  # noqa: BLE001 - a broken blocklist must not show the screen
            log.warning(
                "the privacy blocklist failed (%s); treating the window as private",
                type(error).__name__,
            )
            return True

    def _set_capture_private(self, private: bool) -> None:
        """Tell the capture pipeline to stop reading pixels, or to start again (06 §6.3)."""
        capture = self._capture_target()
        if capture is None:
            return
        try:
            capture.set_private(bool(private))
        except Exception as error:  # noqa: BLE001 - a dead pipeline must not break a turn
            log.warning("capture could not hide the screen (%s)", type(error).__name__)

    def _capture_target(self) -> Any:
        """The object whose `set_private` hides the screen: injected, or the platform's own."""
        if self._capture is not None:
            return self._capture
        candidate = getattr(self._platform, "capture", None)
        if candidate is not None and callable(getattr(candidate, "set_private", None)):
            return candidate
        return None

    def _frame_for_client(self, frame: Frame | None) -> Frame | None:
        """The frame that may leave the machine: the placeholder while a private window is up."""
        if frame is None or not self._refresh_privacy():
            self._save_debug_frame(frame, "sent")
            return frame
        return private_frame(frame.meta, timestamp=frame.timestamp)

    def _log_debug_action(self, tool: str, arguments: Mapping[str, Any]) -> None:
        """Debug: the action, its frame point and the screen point it maps to. Never typed text."""
        shown = {
            key: (f"<{len(value)} chars>" if key == "text" and isinstance(value, str) else value)
            for key, value in arguments.items()
            if key != "why"
        }
        mapped = ""
        mapper = getattr(self._platform, "map_to_stream", None)
        if callable(mapper) and "x" in arguments and "y" in arguments:
            try:
                sx, sy = mapper(float(arguments["x"]), float(arguments["y"]))
                mapped = f" -> screen ({sx:.0f},{sy:.0f})"
            except Exception as error:  # noqa: BLE001 - logging must never stop an action
                mapped = f" -> screen ? ({type(error).__name__})"
        frame = self._latest_frame()
        size = f" on a {frame.width}x{frame.height} frame" if frame is not None else ""
        log.info("debug: action %s %s%s%s", tool, shown, size, mapped)

    def set_debug_frames(self, enabled: bool) -> None:
        """Settings › "Save debug frames", applied at once."""
        self._debug_frames = bool(enabled)
        self._sync_debug_sampler()

    def _sync_debug_sampler(self) -> None:
        """While debug frames are on, also keep the capture's newest frame every 30 s."""
        task = getattr(self, "_debug_sampler", None)
        if not self._debug_frames:
            if task is not None:
                task.cancel()
                self._debug_sampler = None
            return
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._debug_sampler = loop.create_task(self._debug_sample_loop())

    async def _debug_sample_loop(self) -> None:
        while self._debug_frames:
            frame = self._latest_frame()
            if frame is not None:
                self._save_debug_frame(frame, "capture")
            await asyncio.sleep(DEBUG_SAMPLE_SECONDS)

    def _save_debug_frame(self, frame: Frame | None, kind: str) -> None:
        """Write one outgoing frame to `debug-frames/` when the setting is on; keep the newest."""
        if not self._debug_frames or frame is None or not getattr(frame, "jpeg", None):
            return
        age = time.monotonic() - float(getattr(frame, "timestamp", 0.0) or 0.0)
        try:
            path = save_debug_frame(frame, kind)
        except OSError as error:
            log.warning("a debug frame could not be saved (%s)", type(error).__name__)
            path = None
        log.info(
            "debug: frame out (%s) %sx%s, captured %.2f s ago, dhash %s, %d bytes%s",
            kind,
            getattr(frame, "width", "?"),
            getattr(frame, "height", "?"),
            age,
            getattr(frame, "dhash", "?"),
            len(frame.jpeg),
            f", saved {path.name}" if path is not None else "",
        )

    # -- The overlay's own controls ----------------------------------------------------

    def show_overlay(self) -> None:
        """Tray "Open": show the overlay if it is not already up ."""
        if not self._overlay_visible():
            self._view.toggle()

    def toggle_overlay(self) -> None:
        """Tray left click: show the overlay, or hide it."""
        self._view.toggle()

    def open_ask(self) -> None:
        """Tray "Ask…": show the overlay with the cursor in the input box."""
        self._view.focus_input()

    def open_notes(self) -> None:
        """Tray "Notes…": the notes window lands in DB-21."""
        self._view.notice("The notes window arrives with DB-21.")

    def open_settings(self) -> None:
        """Tray "Settings…": the settings window lands in DB-21."""
        self._view.notice("The settings window arrives with DB-21.")

    def request_quit(self) -> None:
        """Tray "Quit": hand over to the app, which owns the shutdown (`on_quit`)."""
        hook = self.on_quit
        if hook is None:
            self._view.notice("Quit needs the app's own shutdown path (app.py).")
            return
        hook()

    def observe_now(self) -> None:
        """Ask the observer for one note now (the notes window will use this in DB-21)."""
        self._observer_hook("observe_now")

    def _overlay_visible(self) -> bool:
        """Whether the view is a widget that is currently visible."""
        visible = getattr(self._view, "isVisible", None)
        try:
            return bool(visible()) if callable(visible) else False
        except Exception:  # noqa: BLE001 - a deleted widget is "not visible"
            return False

    # -- Turns -------------------------------------------------------------------------

    async def ask(self, text: str) -> None:
        """Ask Biflok something and run whatever it decides to do (01's turn flow)."""
        question = (text or "").strip()
        if not question or self._closed:
            return
        if self._client is None:
            self._view.notice(NO_CONNECTION_TEXT)
            return
        if self._busy:
            self._view.notice(BUSY_TEXT)
            return
        await self._run_turn(question, allow_actions=self._allow_actions)

    async def _run_turn(
        self,
        question: str,
        *,
        allow_actions: bool,
        origin: str = "desktop",
        turn_id: str | None = None,
        speak: bool | None = None,
    ) -> None:
        """One turn, typed here or sent from the phone: the same path either way (04 §4.2)."""
        self._turn_origin = origin
        self._turn_allow = bool(allow_actions)
        self._remote_turn_id = turn_id if origin == "phone" else None
        self._begin_turn(question)
        await self._hand_back_keyboard()
        await self._fresh_frame_for_turn()
        result: TurnResult | None = None
        try:
            result = await self._client.turn(
                question,
                frame=frame_data_url(self._frame_for_client(self._latest_frame())),
                context=self._context(),
                active_window=self._active_window(),
                history=self._history_for(question),
                allow_actions=bool(allow_actions),
                on_delta=self._on_delta,
                on_action=self._on_action,
                speak=self._speak if speak is None else bool(speak),
                origin=origin,
                turn_id=turn_id,
            )
        except TurnBusyError:
            self._view.notice(BUSY_TEXT)
        except BiflokError as error:
            self._fail(f"Biflok: {type(error).__name__}", error)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - a client bug must not wedge the overlay
            self._fail("The turn failed locally", error)
        finally:
            await self._end_turn()
        if result is not None:
            await self._complete_turn(question, result)

    async def _fresh_frame_for_turn(self) -> None:
        """Raise the capture rate for the turn and wait briefly for a frame newer than a second.

        At a slow idle rate (one frame per 10 s) the newest frame can be old, so the question would
        be about a screen that has moved on. A platform without a boost (the fake one) is left as
        it is.
        """
        boost = getattr(self._platform, "set_capture_boost", None)
        if not callable(boost):
            return
        try:
            boost(True)
        except Exception as error:  # noqa: BLE001 - a rate change must never stop a turn
            log.debug("the capture boost failed (%s)", type(error).__name__)
            return
        frame = self._latest_frame()
        if frame is None or time.monotonic() - frame.timestamp <= FRESH_FRAME_AGE_SECONDS:
            return
        deadline = time.monotonic() + FRESH_FRAME_WAIT_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(SETTLE_POLL_SECONDS)
            current = self._latest_frame()
            if current is not None and current.timestamp > frame.timestamp:
                return

    def _end_capture_boost(self) -> None:
        boost = getattr(self._platform, "set_capture_boost", None)
        if callable(boost):
            try:
                boost(False)
            except Exception as error:  # noqa: BLE001
                log.debug("the capture boost could not end (%s)", type(error).__name__)

    async def _hand_back_keyboard(self) -> None:
        """A drive turn starts with the keyboard in the overlay, where the user just typed.

        Keys would be refused there (`safety.REASON_OWN_WINDOW`), so the window under the
        overlay gets the keyboard back before the bee looks, and KWin's report of the new
        active window has a moment to arrive.
        """
        if not self._drive:
            return
        platform_window = getattr(self._platform, "active_window", None)
        window = platform_window() if callable(platform_window) else None
        if not is_own_window(window):
            return
        refocus = getattr(self._platform, "refocus_target", None)
        if callable(refocus) and refocus():
            await asyncio.sleep(REFOCUS_SETTLE_SECONDS)

    def _begin_turn(self, question: str) -> None:
        """Enter a turn: reset the per-turn state, tell the overlay, pause the observer."""
        self._busy = True
        self._turn_cancelled = False
        self._stopped_shown = False
        self._actions_this_turn = 0
        self._opened_this_turn = {}
        self._typed_this_turn = False
        self._step_prompted = False
        self._reply_text = ""
        self._ensure_session()
        self._view.add_entry("user", question)
        self._view.begin_reply()
        self._view.set_busy(True)
        self._view.set_action(None)
        self._observer_hook("pause")
        self._refresh_mode()
        self._notify_state()

    async def _end_turn(self) -> None:
        """Leave a turn, whatever happened: the overlay, the observer and the mode go back."""
        self._busy = False
        self._end_capture_boost()
        if self._turn_origin == "phone":
            self._view_call("set_remote_turn", False)
        self._turn_origin = "desktop"
        self._turn_allow = None
        self._remote_turn_id = None
        self._view.set_busy(False)
        self._view.set_action(None)
        if not self._paused:
            self._observer_hook("resume")
        if self._turn_cancelled and self._input is not None:
            # A second sweep: an action that was mid-flight when STOP arrived may have pressed
            # something after the first release (06 §6.1).
            try:
                await self._input.release_all()
            except Exception as error:  # noqa: BLE001 - as above
                log.warning("releasing the pressed keys failed (%s)", type(error).__name__)
        self._refresh_mode()
        self._notify_state()

    async def _complete_turn(self, question: str, result: TurnResult) -> None:
        """Finish a turn: the reply, the history entry, and the task note if it drove."""
        text = result.text or self._reply_text
        self._view.end_reply(text)
        self._remember(question, text)
        if result.cancelled:
            if not self._stopped_shown:
                self._view.notice(STOPPED_TEXT)
        elif result.failed:
            self._view.notice("Biflok ended the turn on an error.")
        if self._actions_this_turn:
            self._note_task_turn(question, text)
        self._notify_state()

    def _on_delta(self, text: str) -> None:
        """One streamed chunk of the reply (02 `turn.delta`)."""
        if not text:
            return
        self._reply_text += text
        self._view.append_reply(text)

    def _remember(self, question: str, reply: str) -> None:
        """Keep this session's chat history for the next `turn.start` (02 `history`)."""
        self._history.append(protocol.HistoryEntry(role="user", text=question))
        self._history.append(protocol.HistoryEntry(role="assistant", text=reply))
        keep = protocol.HISTORY_MAX_ENTRIES
        if len(self._history) > keep:
            del self._history[: len(self._history) - keep]

    def _history_for(self, question: str) -> list[protocol.HistoryEntry]:
        """The chat so far, without earlier rounds of this very request.

        Someone who asks the same again wants it done again; with its old answer in view the
        model repeats that instead of looking.
        """
        asked = _one_line(question, len(question)).casefold()
        kept: list[protocol.HistoryEntry] = []
        skip = False
        for entry in self._history:
            if entry.role == "user":
                skip = _one_line(entry.text, len(entry.text)).casefold() == asked
            if not skip:
                kept.append(entry)
        return kept

    def _context(self) -> dict[str, Any]:
        """The notes context of 05 §5.3, or nothing when notes are off or unknown."""
        if self._store is None:
            return empty_context()
        try:
            return assemble_context(self._store, use_notes=self._use_notes)
        except NotesError as error:
            log.warning("assembling the notes context failed (%s)", type(error).__name__)
            return empty_context()

    # -- Actions -----------------------------------------------------------------------

    async def _on_action(self, request: protocol.ActionRequest) -> protocol.ActionResult:
        """Answer one `action.request`: gate, confirm, run, settle, result (01 step 6)."""
        try:
            return await self._run_action(request)
        except asyncio.CancelledError:
            raise
        except NoFrameError:
            log.warning("no frame to answer %s with; the turn cannot continue", request.tool)
            raise
        except Exception as error:  # noqa: BLE001 - a bug here must not wedge the turn
            log.warning("running %s failed (%s)", request.tool, type(error).__name__)
            return await self._fresh_result(
                request, ok=False, error="the client could not run this action", settle=False
            )

    async def _run_action(self, request: protocol.ActionRequest) -> protocol.ActionResult:
        """The gate, then the confirm card, then the gate again, then the fresh frame."""
        current = getattr(self._client, "current_turn_id", _NO_TURN_TRACKING)
        if current is not _NO_TURN_TRACKING and request.re != current:
            # A late request for a turn that is over must not run under the next turn's (or the
            # desktop's) "Let it drive".
            log.info("refused %s: it belongs to a turn that is over", request.tool)
            return await self._fresh_result(
                request, ok=False, error=STALE_TURN_REASON, settle=False
            )
        decision = self._safety.decide_request(request, context=self._action_context())
        self._view.set_action(describe_action(request))
        self._notify_state()
        if decision.refused:
            self._view.notice(f"Refused: {decision.reason}.")
            log.info("refused %s: %s", request.tool, decision.reason)
            return await self._fresh_result(
                request, ok=False, error=decision.reason, settle=False
            )
        if decision.needs_confirmation:
            if not await self._confirmed(request, decision):
                self._view.notice(f"Denied: {request.tool} ({DECLINED_REASON}).")
                return await self._fresh_result(
                    request, ok=False, note=DECLINED_NOTE, settle=False
                )
            # 06 §6.2 / 04 §4.5: the card can wait 60 s, and the desktop can change under it — a
            # password manager taking the focus, a lock, a STOP. The decision the user answered
            # is not the one the action would run under, so it is made again, now.
            changed = self._regate(request, decision)
            if changed is not None:
                self._view.notice(f"Refused: {changed}.")
                log.info("refused %s after the card: %s", request.tool, changed)
                return await self._fresh_result(
                    request, ok=False, error=changed, settle=False
                )
        if request.tool == ASK_USER_TOOL:
            return await self._ask_user(request)
        if request.tool in OPEN_TOOLS:
            return await self._open(request)
        ok, error = await self._execute(request)
        if ok:
            self._actions_this_turn += 1
            if request.tool in TEXT_TOOLS:
                self._typed_this_turn = True
        return await self._fresh_result(request, ok=ok, error=error, settle=ok)

    async def _open(self, request: protocol.ActionRequest) -> protocol.ActionResult:
        """`desktop.open`: start a program or open a web page, then show the screen after it.

        The launcher only ever starts an installed desktop entry or hands an http(s) address to
        the default browser (`launcher.py`); its errors are fixed sentences, safe to send.
        """
        target = (request.args or {}).get("target")
        again = await self._open_again(target)
        if again is not None:
            self._actions_this_turn += 1
            return await self._fresh_result(request, ok=True, note=again)
        try:
            opened = await asyncio.to_thread(launch, target)
        except LaunchError as error:
            log.info("refused desktop.open: %s", error)
            return await self._fresh_result(request, ok=False, error=str(error), settle=False)
        except Exception as error:  # noqa: BLE001 - a launcher failure is a result, not a crash
            log.warning("desktop.open failed (%s)", type(error).__name__)
            return await self._fresh_result(
                request, ok=False, error=f"the program did not start ({type(error).__name__})",
                settle=False,
            )
        self._actions_this_turn += 1
        if isinstance(opened, Opened) and opened.window_names and not is_url(str(target)):
            self._opened_this_turn[str(target).strip().casefold()] = opened
        note = await self._bring_forward(opened)
        return await self._fresh_result(request, ok=True, note=note)

    async def _open_again(self, target: object) -> str | None:
        """Raise the window of a program this turn already opened; None means: start it.

        Many programs answer every start with one more window, and a model that opens its program
        again to get back to it left eight of them behind. Only this turn's programs: a window
        that was there before is the person's own.
        """
        opened = self._opened_this_turn.get(str(target).strip().casefold())
        raise_window = getattr(self._platform, "bring_forward", None)
        if opened is None or not callable(raise_window):
            return None
        try:
            raise_window(opened.window_names)
        except Exception as error:  # noqa: BLE001 - then it is started again
            log.info("bring_forward failed (%s)", type(error).__name__)
            return None
        await self._sleep(OPEN_SETTLE_SECONDS / 2)
        front = self._window_info()
        if front is None or not _window_is(front, opened.window_names):
            return None
        log.info("desktop.open: %s was open already and is in front", opened.label)
        return (f"{opened.label} was open already; its window is in front again"
                f"{self._window_place()}")

    async def _bring_forward(self, opened: Opened | str) -> str:
        """Wait for the opened program's window, raise it, and say honestly whether it is in front.

        A program that already runs (minimised, or on another desktop) often only gets poked,
        and KWin keeps its window where it was; the model then types into whatever is in front.
        So the KWin helper raises it, and the note tells the model what is really in front.
        """
        if isinstance(opened, str):  # an older launcher (tests): nothing to recognise it by
            await self._sleep(OPEN_SETTLE_SECONDS)
            return opened
        names = tuple(opened.window_names)
        raise_window = getattr(self._platform, "bring_forward", None)
        front: WindowInfo | None = None
        for attempt in range(OPEN_FORWARD_TRIES):
            await self._sleep(OPEN_SETTLE_SECONDS if attempt == 0 else OPEN_SETTLE_SECONDS / 2)
            if names and callable(raise_window):
                try:
                    raise_window(names)
                except Exception as error:  # noqa: BLE001 - raising is a help, not a must
                    log.info("bring_forward failed (%s)", type(error).__name__)
                await self._sleep(0.4)
            front = self._window_info()
            if front is None or not names:
                break
            if _window_is(front, names):
                log.info("desktop.open: %s is in front", opened.label)
                return f"{opened.note}; its window is now in front{self._window_place()}"
        if front is None or not names:
            return f"{opened.note}; look at the screen to check its window is in front"
        log.info("desktop.open: %s did not come to the front (front: %s)", opened.label, front.app)
        return (
            f"{opened.note}, but its window is not in front yet (the window in front is "
            f"{front.app or 'unknown'}). Look at the screen before typing; do not type into "
            "another program."
        )

    def _window_area(self) -> Rect | None:
        """The focused window in frame pixels, where the platform can tell."""
        area = getattr(self._platform, "active_area", None)
        return area() if callable(area) else None

    def _window_place(self) -> str:
        """Where the raised window is, on the 0-1000 grid the model points on.

        Several programs can show a list of folders side by side; without this the model clicked
        in the one that was easier to read.
        """
        rect, frame = self._window_area(), self._latest_frame()
        if rect is None or frame is None:
            return ""
        width, height = frame.meta.frame_width, frame.meta.frame_height
        x0, x1 = round(rect.x / width * 1000), round((rect.x + rect.w) / width * 1000)
        y0, y1 = round(rect.y / height * 1000), round((rect.y + rect.h) / height * 1000)
        return (f", between x {x0} and {x1} and y {y0} and {y1}: everything outside that is "
                "another program")

    def _regate(self, request: protocol.ActionRequest, decision: Decision) -> str | None:
        """Decide the action again right before it runs; a reason means it must not run.

        06 §6.2's gate is a decision about a moment, and the confirmation card puts up to 60 s
        between the decision and the action. Anything the gate refuses now — a blocklisted
        window that took the focus, a lock, a STOP, a vanished "Let it drive" — refuses the
        action; a confirmation the earlier answer does not cover refuses it too, because asking a
        stale question again would be a second card for a decision nobody has seen.
        """
        fresh = self._safety.decide_request(request, context=self._action_context())
        if fresh.refused:
            return fresh.reason or CHANGED_REASON
        if fresh.confirmation != decision.confirmation:
            return CHANGED_REASON
        return None

    def _action_context(self) -> ActionContext:
        """What the gate needs to know right now (06 §6.2).

        The privacy blocklist is asked on the way in: this runs before every decision, so the
        capture pipeline is hidden and the overlay says so at the same moment the gate refuses.
        """
        self._refresh_privacy()
        return ActionContext(
            cancelled=self._turn_cancelled,
            screen_locked=self._screen_locked,
            paused=self._paused,
            allow_actions=self._drive,
            active_window=self._window_info(),
            overlay_rect=self._overlay_rect(),
            content_rect=self._content_rect(),
            actions_this_turn=self._actions_this_turn,
            typed_this_turn=self._typed_this_turn,
            step_prompted=self._step_prompted,
        )

    async def _confirmed(self, request: protocol.ActionRequest, decision: Decision) -> bool:
        """Show the confirm card and wait for the answer; a timeout or no card is a No."""
        if self._confirmer is None:
            log.warning("no confirmation card is wired; refusing %s", request.tool)
            self._view.notice(NO_CONFIRMER_REASON.capitalize() + ".")
            return False
        prompt = self._prompt(request, decision)
        if decision.step_prompt:
            self._step_prompted = True  # 06 §6.2: the 15-step question is asked once
        self._view.notice(f"Waiting for your answer: {prompt.detail}")
        try:
            if self._shared():
                # 04 §4.3: the phone may answer this card too; the first answer wins.
                allowed = await self._remote.confirm(
                    request.id,
                    self._confirmer.confirm(prompt),
                    text=prompt.detail,
                    reason=_confirm_reason(request, decision),
                )
            else:
                allowed = await self._confirmer.confirm(prompt)
        except Exception as error:  # noqa: BLE001 - a broken card is a No, never a Yes
            log.warning("the confirmation card failed (%s)", type(error).__name__)
            return False
        if self._turn_cancelled:
            log.info("STOP arrived while the card was up; the answer is ignored")
            return False
        return bool(allowed)

    def _prompt(self, request: protocol.ActionRequest, decision: Decision) -> ActionPrompt:
        """The confirmation the card shows (04 §4.5): action, why, and the target point."""
        frame = self._latest_frame()
        pairs = POINT_TOOLS.get(request.tool, ())
        point = _point_of(request.args, *pairs[0]) if pairs else None
        why = decision.confirmation or getattr(request, "why", None) or ""
        return ActionPrompt(
            tool=request.tool,
            detail=describe_action(request),
            why=str(why),
            x=None if point is None else point[0],
            y=None if point is None else point[1],
            frame_jpeg=None if frame is None else frame.jpeg,
            # A phone's turn leaves the card up as long as the shared wait (04 §4.3), so the
            # 150 s timeout, not the card's own timer, is what declines it.
            timeout_seconds=(
                self._remote.timeout + 5.0 if self._turn_origin == "phone" else self._confirm_timeout
            ),
        )

    async def _execute(self, request: protocol.ActionRequest) -> tuple[bool, str | None]:
        """Run one action through `InputController`; return (ok, error).

        The error text is a fixed sentence with the exception's *type*: a keysym can be one
        character of typed text, and 06 §6.5 keeps typed text out of everything that leaves the
        machine.
        """
        controller = self._input
        if controller is None:
            return False, "no input controller"
        tool = request.tool
        arguments: Mapping[str, Any] = request.args or {}
        if self._debug_frames:
            self._log_debug_action(tool, arguments)
        try:
            if tool == "desktop.click":
                await controller.click(
                    _number(arguments, "x"),
                    _number(arguments, "y"),
                    button=str(arguments.get("button") or "left"),
                    count=_integer(arguments.get("count", 1)),
                    ctrl=arguments.get("ctrl") is True,
                )
            elif tool == "desktop.move":
                await controller.move(_number(arguments, "x"), _number(arguments, "y"))
            elif tool == "desktop.scroll":
                await controller.scroll(
                    _number(arguments, "x"),
                    _number(arguments, "y"),
                    _integer(arguments.get("dx", 0)),
                    _integer(arguments.get("dy", 0)),
                )
            elif tool == "desktop.drag":
                await controller.drag(
                    _number(arguments, "x1"),
                    _number(arguments, "y1"),
                    _number(arguments, "x2"),
                    _number(arguments, "y2"),
                    button=str(arguments.get("button") or "left"),
                )
            elif tool in TEXT_TOOLS:
                await controller.type_text(with_home(str(arguments.get("text") or "")))
                if tool == "desktop.type_submit":
                    await controller.press_combo("Return")
            elif tool == "desktop.key":
                await controller.press_combo(str(arguments.get("keys") or ""))
            elif tool == "desktop.wait":
                seconds = _number(arguments, "seconds", default=WAIT_MIN_SECONDS)
                await self._sleep(min(max(seconds, WAIT_MIN_SECONDS), WAIT_MAX_SECONDS))
            elif tool in ("desktop.look", "desktop.done"):
                pass  # the fresh frame (look) or the server's own reply (done) is the answer
            else:
                return False, "the client does not run this tool"
        except (InputError, ValueError, TypeError) as error:
            log.warning("the action %s failed (%s)", tool, type(error).__name__)
            return False, f"the input did not accept the action ({type(error).__name__})"
        log.info("ran %s", tool)
        return True, None

    async def _ask_user(self, request: protocol.ActionRequest) -> protocol.ActionResult:
        """`desktop.ask_user`: the overlay's question card, whose answer is the result's note.

        02's tool table: "Overlay prompt; the answer comes back as the result note." So a Send
        answers `ok:true, note:<the text>`, and Cancel or a card nobody answered answers
        `ok:false` with a fixed note — never the typed text in `error`, which the model reads as
        a failure. Without a card the question is not asked at all (fail closed) rather than
        invented.
        """
        question = str((request.args or {}).get("question") or "").strip()
        asker = self._asker
        if not question or asker is None:
            log.warning("no question card is wired; the question was not asked")
            self._view.notice(NO_ASKER_REASON.capitalize() + ".")
            return await self._fresh_result(
                request, ok=False, note=ASK_UNAVAILABLE_REASON, settle=False
            )
        self._view.notice(f"Desktop Bee asks: {_one_line(question, QUESTION_MAX_CHARS)}")
        try:
            if self._shared():
                local, by = await self._remote.ask(
                    request.id, self._ask_locally(asker, question), question=question
                )
                if by == "phone":
                    answer = AskAnswer(text=str(local))
                elif isinstance(local, AskAnswer):
                    answer = local
                else:
                    answer = AskAnswer(timed_out=True)
            else:
                answer = await asker.ask(question)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - a broken card is "no answer", never a crash
            log.warning("the question card failed (%s)", type(error).__name__)
            answer = AskAnswer()
        if answer.text is None:
            note = ASK_TIMEOUT_NOTE if answer.timed_out else ASK_CANCELLED_NOTE
            log.info(
                "no answer to the question (%s)",
                "timed out" if answer.timed_out else "cancelled",
            )
            return await self._fresh_result(request, ok=False, note=note, settle=False)
        return await self._fresh_result(request, ok=True, note=answer.text, settle=False)

    async def _fresh_result(
        self,
        request: protocol.ActionRequest,
        *,
        ok: bool,
        error: str | None = None,
        note: str | None = None,
        settle: bool = True,
    ) -> protocol.ActionResult:
        """The `action.result` with a fresh frame (02), after the screen settles when it ran.

        `note` is 02's own field for what the user said (`"user declined"`, a `desktop.ask_user`
        answer); `error` is for real failures. The frame is `_frame_for_client()`'s, so a
        blocklisted window is never uploaded here either (06 §6.3).
        """
        frame = (
            await settle_frame(self._platform, sleep=self._sleep, clock=self._clock)
            if settle
            else self._latest_frame()
        )
        data = frame_data_url(self._frame_for_client(frame))
        if data is None:
            raise NoFrameError("there is no frame to send")
        age = time.monotonic() - frame.timestamp if ok and settle and frame is not None else 0.0
        if age > STALE_FRAME_SECONDS:
            log.warning("the newest frame is %.0f s old: the screen capture is stuck", age)
            stale = STALE_FRAME_NOTE.format(age=age)
            note = f"{note} {stale}" if note else stale
        failure = error
        if not ok and failure is None and note is None:
            failure = "the action failed"
        return protocol.ActionResult(
            re=request.id,
            ok=ok,
            error=None if ok else failure,
            frame=data,
            active_window=self._active_window(),
            note=note,
        )

    # -- The owner's phone (android-app-plan/04) ------------------------------------------

    @property
    def _drive(self) -> bool:
        """"Let it drive" for the turn in flight: the phone's choice for a phone turn."""
        return self._allow_actions if self._turn_allow is None else self._turn_allow

    @property
    def remote_allowed(self) -> bool:
        return self._remote_allowed

    @property
    def phones(self) -> int:
        return self._phones

    def set_remote(self, allowed: bool, may_drive: bool | None = None) -> None:
        """The settings window's two phone checkboxes (04 §4.5)."""
        self._remote_allowed = bool(allowed)
        if may_drive is not None:
            self._remote_may_drive = bool(may_drive)
        if not self._remote_allowed and self._busy and self._turn_origin == "phone":
            # Opting out stops the phone's turn in flight too (06 §6.1).
            self.request_stop()
        self._notify_state()

    def _bind_client(self, client: BiflokClient | None) -> None:
        if client is None:
            return
        client.on_remote = self.handle_remote
        client.on_connected = self._on_connected

    def _shared(self) -> bool:
        """Whether a card is shared with the phone: one is watching, or it asked (04 §4.3)."""
        return self._turn_origin == "phone" or self._phones > 0

    async def _send_remote(self, message: protocol.ClientMessage) -> bool:
        client = self._client
        send = getattr(client, "send_remote", None)
        if client is None or not client.connected or not callable(send):
            return False
        return await send(message)

    def _remote_state(self) -> protocol.RemoteState:
        window = self._window_info()
        return protocol.RemoteState(
            allowed=self._remote_allowed,
            mode=str(self._mode),
            active_app=(window.app[:120] or None) if window is not None else None,
        )

    def _push_remote_state(self, *, force: bool = False) -> None:
        """Tell Biflok about the opt-in and the mode when either changed (02 §B)."""
        client = self._client
        if client is None or not client.connected:
            return
        message = self._remote_state()
        key = (message.allowed, message.mode, message.active_app)
        if not force and key == self._remote_state_sent:
            return
        self._remote_state_sent = key
        self._spawn(self._send_remote(message), "remote.state")

    def _on_connected(self) -> None:
        """A new session: the phone count starts at zero, and Biflok hears our state again."""
        self._phones = 0
        self._remote_state_sent = None
        self._push_remote_state(force=True)

    async def handle_remote(self, message: protocol.ServerMessage) -> None:
        """One `remote.*` message relayed from the owner's phone (02 §B)."""
        if isinstance(message, protocol.RemoteTurn):
            await self.start_remote_turn(message)
        elif isinstance(message, protocol.RemoteCancel):
            client_turn = getattr(self._client, "current_turn_id", None)
            if self._busy and message.re in {self._remote_turn_id, client_turn}:
                await self._stop()
        elif isinstance(message, protocol.RemoteConfirm):
            self._remote.answer_confirm(message.re, message.ok)
        elif isinstance(message, protocol.RemoteAnswer):
            self._remote.answer_question(message.re, message.text)
        elif isinstance(message, protocol.RemoteSnapshot):
            await self._snapshot(message.id)
        elif isinstance(message, protocol.RemoteWatch):
            if self._remote_allowed:
                self.set_watching(message.on)
        elif isinstance(message, protocol.Notice):
            self.show_notice(message.title, message.text)
        elif isinstance(message, protocol.RemoteAttached):
            self._phones = int(message.phones)
            self._view_call("set_phone_connected", self._phones > 0)
            tray_call = getattr(self._tray, "set_phone_connected", None)
            if callable(tray_call):
                tray_call(self._phones > 0)

    def show_notice(self, title: str, text: str) -> None:
        """A notification Biflok routed to this computer: a desktop toast, and a line here."""
        title = (title or "").strip() or "Biflok"
        text = (text or "").strip()
        if not text:
            return
        tray_call = getattr(self._tray, "show_notice", None)
        if callable(tray_call):
            try:
                tray_call(title, text)
            except Exception as error:  # noqa: BLE001 - a notification must never break the session
                log.warning("the notification could not be shown (%s)", type(error).__name__)
        self._view.notice(f"{title}: {text}")

    def remote_refusal(self) -> str | None:
        """Why a phone's turn may not run now, or None (04 §4.2)."""
        if not self._remote_allowed:
            return "control from the phone is off on this PC"
        if self._closed or self._client is None:
            return "Desktop Bee is not connected"
        if self._busy:
            return "a turn is already running"
        if self._paused:
            return "Desktop Bee is paused"
        if self._screen_locked:
            return "the screen is locked"
        return None

    async def start_remote_turn(self, message: protocol.RemoteTurn) -> bool:
        """Run a phone's turn like a typed one, with "From your phone" on the overlay (04 §4.2)."""
        reason = self.remote_refusal()
        if reason is not None:
            log.info("a turn from the phone was refused: %s", reason)
            return False
        text = (message.text or "").strip()
        if not text:
            return False
        allow = bool(message.allow_actions) and self._remote_may_drive
        self._view_call("set_remote_turn", True)
        await self._run_turn(
            text, allow_actions=allow, origin="phone", turn_id=message.id, speak=message.speak
        )
        return True

    async def _snapshot(self, snapshot_id: str) -> None:
        """`remote.snapshot`: the newest masked frame, or `private` (04 §4.4). Never on disk."""
        if not self._remote_allowed:
            result = protocol.SnapshotResult(re=snapshot_id, frame=None, private=True)
        else:
            def latest() -> Frame | None:
                frame = self._latest_frame()
                self._save_debug_frame(frame, "snapshot")
                return frame

            result = await take_snapshot(
                snapshot_id,
                latest_frame=latest,
                is_private=self._refresh_privacy,
                active_window=self._active_window,
                sleep=self._sleep,
            )
        await self._send_remote(result)

    def _ask_locally(self, asker: Asker, question: str) -> Awaitable[AskAnswer]:
        """The PC's question card; for a phone's turn it waits as long as the phone may."""
        if self._turn_origin == "phone":
            try:
                accepts = "timeout" in inspect.signature(asker.ask).parameters
            except (TypeError, ValueError):
                accepts = False
            if accepts:
                return asker.ask(question, timeout=self._remote.timeout + 5.0)
        return asker.ask(question)

    def _view_call(self, name: str, *args: Any) -> None:
        """Call an optional overlay hook; a view without it (or a dead one) is fine."""
        method = getattr(self._view, name, None)
        if not callable(method):
            return
        try:
            method(*args)
        except Exception as error:  # noqa: BLE001 - a dead widget must not stop a turn
            log.warning("the overlay's %s failed (%s)", name, type(error).__name__)

    # -- The kill switch (06 §6.1) -----------------------------------------------------

    async def _stop(self) -> None:
        """STOP: cancel the turn, release every key and button, refuse the rest of it."""
        self._turn_cancelled = True
        self._stopped_shown = True
        self._remote.cancel_all()
        # A question still on screen must go: its answer would arrive after the cancel.
        dismiss = getattr(self._asker, "dismiss", None)
        if dismiss is not None:
            try:
                dismiss()
            except Exception as error:  # noqa: BLE001 - STOP must never raise
                log.warning("closing the question card failed (%s)", type(error).__name__)
        self._view.set_action(None)
        self._view.notice(STOPPED_TEXT)
        log.info("STOP: cancelling the turn and releasing the input")
        if self._client is not None:
            try:
                await self._client.cancel()
            except Exception as error:  # noqa: BLE001 - STOP must never raise
                log.warning("STOP could not reach Biflok (%s)", type(error).__name__)
        if self._input is not None:
            try:
                await self._input.release_all()
            except Exception as error:  # noqa: BLE001 - as above
                log.warning("releasing the pressed keys failed (%s)", type(error).__name__)
        self._notify_state()

    async def stop(self) -> None:
        """The kill switch, for anyone awaiting it: the overlay's STOP, the tray, the hotkey."""
        await self._stop()

    def request_stop(self) -> None:
        """The kill switch from a Qt widget's signal: run it on the loop."""
        self._spawn(self._stop(), "stop")

    def request_reconnect(self) -> None:
        """Tray "Reconnect": run the reconnect on the loop."""
        self._spawn(self.reconnect(), "reconnect")

    async def _on_hotkey(self, name: str) -> None:
        """A global shortcut went down (04 §4.2.5)."""
        if name == "stop":
            await self._stop()
        elif name == "watch":
            self.toggle_watching()
        elif name == "overlay":
            self.toggle_overlay()
        elif name == "ask":
            self.open_ask()
        elif name == "talk":
            log.debug("push-to-talk arrives with DB-22")

    async def _on_hotkey_released(self, name: str) -> None:
        """A global shortcut came back up; only `talk` cares (DB-22)."""
        if name == "talk":
            log.debug("push-to-talk release arrives with DB-22")

    # -- The note store ----------------------------------------------------------------

    def _ensure_session(self) -> None:
        """Open a note session if there is none (05 §5.1)."""
        if self._store is None:
            return
        try:
            if self._store.current_session() is None:
                self._store.start_session()
        except NotesError as error:
            log.warning("the note store could not open a session (%s)", type(error).__name__)

    def _end_session(self) -> None:
        """Close the open note session (05 §5.1: it ends on stop-watching)."""
        if self._store is None:
            return
        try:
            self._store.end_session()
        except NotesError as error:
            log.warning("the note store could not close the session (%s)", type(error).__name__)

    def _note_task_turn(self, question: str, reply: str) -> None:
        """Write the one "task" note of a driving turn (05 §5.2).

        The observer owns the note store in DB-19, so its `note_task_turn` writes it when there
        is one; without an observer, this controller writes the note itself.
        """
        if self._observer is not None:
            written = self._observer_hook("note_task_turn", question, reply)
            if written is not None:
                return
        self._store_task_note(question, reply)

    def _store_task_note(self, question: str, reply: str) -> None:
        """Insert the task note straight into the store (05 §5.2)."""
        if self._store is None:
            return
        try:
            self._store.add_note(task_note_text(question, reply), source=SOURCE_TASK)
        except NotesError as error:
            log.warning("the task note could not be written (%s)", type(error).__name__)

    # -- The observer seam -------------------------------------------------------------

    def _observer_hook(self, name: str, *arguments: Any) -> Any:
        """Call one observer hook, sync or async, swallowing nothing but logging failures."""
        observer = self._observer
        if observer is None:
            return None
        hook = getattr(observer, name, None)
        if hook is None:
            log.debug("the observer has no %s hook", name)
            return None
        try:
            result = hook(*arguments)
        except Exception as error:  # noqa: BLE001 - the observer must not break a turn
            log.warning("the observer's %s failed (%s)", name, type(error).__name__)
            return None
        if inspect.isawaitable(result):
            self._spawn(result, f"observer.{name}")
            return True
        return True

    def _observer_paused(self) -> bool:
        """Whether the observer says it is paused (05 §5.2's own pause, e.g. screen lock)."""
        observer = self._observer
        if observer is None:
            return False
        value = getattr(observer, "paused", False)
        try:
            return bool(value() if callable(value) else value)
        except Exception:  # noqa: BLE001 - a broken observer is "not paused"
            return False

    # -- Odds and ends -----------------------------------------------------------------

    def _latest_frame(self) -> Frame | None:
        """The newest frame, or None before the platform started."""
        return self._platform.latest_frame() if self._platform is not None else None

    def _window_info(self) -> WindowInfo | None:
        """The focused window, as the KWin helper last reported it."""
        return self._platform.active_window() if self._platform is not None else None

    def _overlay_rect(self) -> Rect | None:
        """Where the overlay is, so the gate can refuse clicks inside it (01, 06 §6.2)."""
        return self._platform.overlay_rect() if self._platform is not None else None

    def _content_rect(self) -> Rect | None:
        """The screen's part of the frame, i.e. the frame without its letterbox."""
        frame = self._latest_frame()
        return None if frame is None else frame.meta.letterbox

    def _active_window(self) -> protocol.ActiveWindow | None:
        """The focused window in the protocol's shape (02)."""
        info = self._window_info()
        if info is None:
            return None
        rect = self._window_area()
        area = None if rect is None else protocol.WindowArea(
            x=max(0, round(rect.x)), y=max(0, round(rect.y)), w=round(rect.w), h=round(rect.h))
        return protocol.ActiveWindow(app=info.app, title=info.title, area=area)

    def _fail(self, what: str, error: BaseException) -> None:
        """Show a failure in the overlay and in the log, with the exception's type only."""
        log.warning("%s (%s)", what, type(error).__name__)
        self._view.notice(f"{what} ({type(error).__name__}).")
        self._error = f"{what} ({type(error).__name__})"
        self._notify_state()

    def _loop(self) -> asyncio.AbstractEventLoop | None:
        """The running loop, or None when there is none."""
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return None

    def _spawn(self, awaitable: Awaitable[Any], name: str) -> None:
        """Run `awaitable` as a task when a loop is running; drop it (and log) otherwise."""
        loop = self._loop()
        if loop is None:
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            log.warning("%s needs a running event loop; dropped", name)
            return
        loop.create_task(_logged(awaitable, name))

    def _cancel_pause(self) -> None:
        """Cancel the pending unpause timer."""
        if self._pause_handle is not None:
            self._pause_handle.cancel()
            self._pause_handle = None


async def _logged(awaitable: Awaitable[Any], name: str) -> None:
    """Await `awaitable`, logging a failure by type instead of letting it vanish."""
    try:
        await awaitable
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001 - a background task's failure is not fatal
        log.warning("%s failed (%s)", name, type(error).__name__)


def _point_of(arguments: Mapping[str, Any], x_key: str, y_key: str) -> tuple[float, float] | None:
    """The two numbers under `x_key`/`y_key`, or None when they are not numbers."""
    values: list[float] = []
    for name in (x_key, y_key):
        value = arguments.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        values.append(float(value))
    return values[0], values[1]


def _number(arguments: Mapping[str, Any], key: str, *, default: float | None = None) -> float:
    """A finite number from the action's arguments; `ValueError` when it is not one."""
    value = arguments.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} is not a number")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"{key} is not finite")
    return number


def _integer(value: Any) -> int:
    """A small integer argument (a click count, a scroll step)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("not a number")
    return int(value)


def _one_line(text: str, limit: int) -> str:
    """`text` flattened to one line and cut to `limit` characters."""
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[: max(0, limit - 1)].rstrip() + "…"


__all__ = [
    "ACTION_TEXT_MAX_CHARS",
    "ASK_CANCELLED_NOTE",
    "ASK_TIMEOUT_SECONDS",
    "ASK_TIMEOUT_NOTE",
    "ASK_UNAVAILABLE_REASON",
    "ASK_USER_TOOL",
    "BUSY_TEXT",
    "CHANGED_REASON",
    "CONFIRM_TIMEOUT_SECONDS",
    "CONNECT_TIMEOUT_SECONDS",
    "DECLINED_NOTE",
    "DECLINED_REASON",
    "NO_ASKER_REASON",
    "NO_CONFIRMER_REASON",
    "NO_CONNECTION_TEXT",
    "PAUSE_MINUTES",
    "PRIVATE_WINDOW_TEXT",
    "QUESTION_MAX_CHARS",
    "REPLY_FIRST_LINE_MAX",
    "STOPPED_TEXT",
    "TASK_NOTE_MAX_CHARS",
    "ActionPrompt",
    "AskAnswer",
    "Asker",
    "Confirmer",
    "ControllerState",
    "Mode",
    "NoFrameError",
    "NullView",
    "Observer",
    "SessionController",
    "TrayLike",
    "View",
    "describe_action",
    "frame_data_url",
    "private_frame",
    "settle_frame",
    "task_note_text",
]
