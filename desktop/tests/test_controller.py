"""DB-20: `SessionController` on the fake platform, with a fake client (01, 04 §4.4, 06 §6.1).

Three layers, on purpose:

* **The controller alone** — a real `FakePlatform`, a real `NotesStore`, the real `SafetyGate` and
  `InputController`, and a scripted `FakeClient` that records what `turn.start` carried and can
  call the controller's delta and action handlers. This is where the modes, the gate-before-input
  order, the settle step, the task note and the kill switch are pinned down. No Qt.
* **The seams** — `settle_frame`, `describe_action`, `frame_data_url` as units.
* **The app's own wiring against a fake server** — `app.build_wiring` over the real
  `BiflokClient`, an in-process `websockets` server, the real `Overlay` and the real confirm card:
  ask a question and see the reply stream into the transcript, turn "Let it drive" on and watch
  the server's `desktop.click` land in the fake platform, answer the card with Allow and with
  Deny, and press STOP. That is DB-20's acceptance criterion, run headless.

The fake clock is injected everywhere (`sleep` + `clock`), so the settle window costs no real
time, and the fake client never touches a socket.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from biflok_desktop_bee import app as bee_app
from biflok_desktop_bee import protocol
from biflok_desktop_bee.client import BiflokClient, BiflokError, TurnResult
from biflok_desktop_bee.config import Config
from biflok_desktop_bee.controller import (
    ASK_CANCELLED_NOTE,
    ASK_TIMEOUT_NOTE,
    ASK_UNAVAILABLE_REASON,
    DECLINED_NOTE,
    DECLINED_REASON,
    NO_CONNECTION_TEXT,
    PRIVATE_WINDOW_TEXT,
    STOPPED_TEXT,
    ActionPrompt,
    AskAnswer,
    ControllerState,
    Mode,
    NullView,
    SessionController,
    describe_action,
    frame_data_url,
    settle_frame,
    task_note_text,
)
from biflok_desktop_bee.input import InputController
from biflok_desktop_bee.notes import SOURCE_TASK, NotesStore
from biflok_desktop_bee.platform.base import Rect, Frame, FrameMeta, WindowInfo
from biflok_desktop_bee.platform.fake import DEFAULT_OVERLAY_RECT, FakePlatform
from biflok_desktop_bee.safety import (
    CONFIRM_STEPS,
    REASON_ACTIONS_OFF,
    REASON_CANCELLED,
    REASON_OVERLAY,
    REASON_PAUSED,
    REASON_PRIVATE_CLASS,
    REASON_PRIVATE_TITLE,
    REASON_SCREEN_LOCKED,
    STEP_PROMPT_AFTER,
)

#: A distinctive but harmless token: this never reaches a real Secret Service.
TOKEN = "rtn_DB20-not-a-real-token-71d2"


# -- Doubles ---------------------------------------------------------------------------------


class FakeClock:
    """A clock and a sleep that only move when asked, so settle costs no real time."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += float(seconds)


class FakeClient:
    """The `BiflokClient` surface the controller uses, scripted per test.

    `script(client, turn_options, cancel_event)` runs one turn: it calls
    `turn_options["on_delta"](text)` and `await turn_options["on_action"](request)` exactly as the
    real client would, and returns the `TurnResult` the server's `turn.reply` means.
    """

    def __init__(self, script=None) -> None:
        self.script = script
        self.turns: list[dict] = []
        self.cancelled = 0
        self.connected = True
        self.busy = False
        self.closed = False
        self.started = 0
        self.cancel_event = asyncio.Event()

    async def start(self) -> None:
        self.started += 1

    async def wait_connected(self, timeout: float | None = None):
        return None

    async def close(self) -> None:
        self.closed = True
        self.connected = False

    async def cancel(self, turn_id: str | None = None) -> bool:
        self.cancelled += 1
        self.cancel_event.set()
        return True

    async def turn(self, text: str, **options):
        self.turns.append({"text": text, **options})
        self.busy = True
        self.cancel_event = asyncio.Event()
        try:
            if self.script is None:
                return TurnResult(turn_id="turn-1", text="")
            return await self.script(self, self.turns[-1], self.cancel_event)
        finally:
            self.busy = False


class RecordingView:
    """The overlay, recorded: every `View` call the controller makes."""

    def __init__(self) -> None:
        self.states: list[ControllerState] = []
        self.entries: list[tuple[str, str]] = []
        self.deltas: list[str] = []
        self.replies: list[str] = []
        self.actions: list[str | None] = []
        self.notices: list[str] = []
        self.busy: list[bool] = []
        self.focused = 0
        self.toggles = 0
        self.begins = 0

    def set_state(self, state: ControllerState) -> None:
        self.states.append(state)

    def add_entry(self, role: str, text: str) -> None:
        self.entries.append((role, text))

    def begin_reply(self) -> None:
        self.begins += 1

    def append_reply(self, text: str) -> None:
        self.deltas.append(text)

    def end_reply(self, text: str) -> None:
        self.replies.append(text)

    def set_action(self, line: str | None) -> None:
        self.actions.append(line)

    def notice(self, text: str) -> None:
        self.notices.append(text)

    def set_busy(self, busy: bool) -> None:
        self.busy.append(busy)

    def focus_input(self) -> None:
        self.focused += 1

    def clear_transcript(self) -> None:
        self.cleared = getattr(self, "cleared", 0) + 1

    def toggle(self) -> None:
        self.toggles += 1

    @property
    def action_lines(self) -> list[str]:
        return [line for line in self.actions if line]

    @property
    def modes(self) -> list[Mode]:
        return [state.mode for state in self.states]


class FakeConfirmer:
    """The confirm card, answering whatever the test says."""

    def __init__(self, answer: bool = True) -> None:
        self.answer = answer
        self.prompts: list[ActionPrompt] = []

    async def confirm(self, prompt: ActionPrompt) -> bool:
        self.prompts.append(prompt)
        return bool(self.answer)


class FakeObserver:
    """DB-19's observer, as the controller sees it: sync hooks that record their calls."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self._paused = False

    def start(self) -> None:
        self.calls.append(("start",))

    def stop(self) -> None:
        self.calls.append(("stop",))

    def pause(self) -> None:
        self._paused = True
        self.calls.append(("pause",))

    def resume(self) -> None:
        self._paused = False
        self.calls.append(("resume",))

    def paused(self) -> bool:
        return self._paused

    def observe_now(self) -> None:
        self.calls.append(("observe_now",))

    def note_task_turn(self, request: str, reply: str) -> None:
        self.calls.append(("note_task_turn", request, reply))

    @property
    def names(self) -> list[str]:
        return [call[0] for call in self.calls]


class FakeAsker:
    """The overlay's question card, answering whatever the test says (02's `desktop.ask_user`)."""

    def __init__(self, text: str | None = "yes", *, timed_out: bool = False) -> None:
        self.reply = AskAnswer(text=text, timed_out=timed_out)
        self.questions: list[str] = []

    async def ask(self, question: str) -> AskAnswer:
        self.questions.append(question)
        return self.reply


class FakeCapture:
    """A capture pipeline whose only interesting part here is `set_private` (06 §6.3)."""

    def __init__(self) -> None:
        self.calls: list[bool] = []

    def set_private(self, private: bool) -> None:
        self.calls.append(bool(private))

    @property
    def private(self) -> bool | None:
        """The last thing the controller told the pipeline, or None while it told nothing."""
        return self.calls[-1] if self.calls else None


def placeholder_jpeg(frame: Frame) -> bytes:
    """06 §6.3's placeholder for `frame`'s geometry, drawn by `capture.py` itself."""
    from biflok_desktop_bee.capture import private_frame

    return private_frame(frame.meta, timestamp=frame.timestamp).jpeg


def data_url_bytes(url: str) -> bytes:
    """The bytes behind a `data:image/jpeg;base64,…` string (02)."""
    return base64.b64decode(url.split(",", 1)[1])


def action(
    tool: str,
    args: dict | None = None,
    *,
    why: str | None = None,
    needs_confirmation: bool = False,
    request_id: str = "action-1",
) -> protocol.ActionRequest:
    """One `action.request` as the server sends it (02)."""
    return protocol.ActionRequest(
        id=request_id,
        re="turn-1",
        tool=tool,
        args=args or {},
        why=why,
        needs_confirmation=needs_confirmation,
    )


def answer(
    tool: str,
    args: dict | None = None,
    *,
    why: str | None = None,
    needs_confirmation: bool = False,
) -> object:
    """A script that runs one action and reports its result."""

    async def script(client: FakeClient, turn: dict, cancel: asyncio.Event):
        result = await turn["on_action"](
            action(tool, args, why=why, needs_confirmation=needs_confirmation)
        )
        script.results.append(result)  # type: ignore[attr-defined]
        return TurnResult(turn_id="turn-1", text="Done.")

    script.results = []  # type: ignore[attr-defined]
    return script


async def build(
    tmp_path,
    *,
    script=None,
    confirmer: FakeConfirmer | None = None,
    observer: FakeObserver | None = None,
    client: FakeClient | None = None,
    asker=None,
    capture=None,
    use_notes: bool = True,
    start: bool = True,
):
    """A controller wired to the fake platform, a real note store and the doubles."""
    platform = FakePlatform()
    await platform.start(None)
    clock = FakeClock()
    store = NotesStore(tmp_path / "notes.db")
    client = FakeClient(script) if client is None else client
    view = RecordingView()
    controller = SessionController(
        platform=platform,
        client=client,
        store=store,
        input_controller=InputController(platform, sleep=clock.sleep),
        view=view,
        confirmer=confirmer,
        asker=asker,
        observer=observer,
        capture=capture,
        sleep=clock.sleep,
        clock=clock,
        connect_timeout=0.1,
        confirm_timeout=0.5,
        use_notes=use_notes,
    )
    if start:
        await controller.start()
    return SimpleNamespace(
        platform=platform,
        clock=clock,
        store=store,
        client=client,
        view=view,
        controller=controller,
        confirmer=confirmer,
        asker=asker,
        capture=capture,
        observer=observer,
    )


async def wait_until(predicate, timeout: float = 5.0) -> None:
    """Await `predicate()` becoming true, on the running loop."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        assert loop.time() < deadline, "the condition never became true"
        await asyncio.sleep(0.01)


# -- A question: turn.start, deltas, the reply ----------------------------------------------


async def test_a_question_streams_the_reply_into_the_overlay(tmp_path):
    async def script(client, turn, cancel):
        turn["on_delta"]("Your screen ")
        turn["on_delta"]("shows a **fake** desktop.")
        return TurnResult(turn_id="turn-1", text="Your screen shows a **fake** desktop.")

    bee = await build(tmp_path, script=script)

    await bee.controller.ask("What is on my screen?")

    assert bee.view.deltas == ["Your screen ", "shows a **fake** desktop."]
    assert ("user", "What is on my screen?") in bee.view.entries
    assert bee.view.begins == 1
    assert bee.view.replies == ["Your screen shows a **fake** desktop."]
    assert bee.view.busy == [True, False]
    assert Mode.ASKING in bee.view.modes  # 06 §6.1: Let it drive is off
    assert bee.controller.mode is Mode.IDLE
    assert bee.client.turns[0]["text"] == "What is on my screen?"


async def test_the_turn_carries_the_frame_the_notes_and_let_it_drive_off(tmp_path):
    bee = await build(tmp_path)
    bee.controller.start_watching()
    bee.store.add_note("Editing the budget", app="org.kde.dolphin")

    await bee.controller.ask("What am I doing?")

    turn = bee.client.turns[0]
    assert turn["frame"].startswith("data:image/jpeg;base64,")
    assert [note["text"] for note in turn["context"]["notes"]] == ["Editing the budget"]
    assert turn["allow_actions"] is False  # 06 §6.1: off by default every session
    assert turn["active_window"] == protocol.ActiveWindow(
        app="org.kde.dolphin", title="Home - Dolphin"
    )
    assert turn["history"] == []


async def test_the_same_request_again_goes_without_its_old_answer(tmp_path):
    bee = await build(tmp_path)

    await bee.controller.ask("Open Downloads")
    await bee.controller.ask("What is in it?")
    await bee.controller.ask("open  downloads")

    sent = bee.client.turns[2]["history"]
    assert [entry.text for entry in sent if entry.role == "user"] == ["What is in it?"]
    assert len(sent) == 2


async def test_the_previous_turn_becomes_the_history(tmp_path):
    bee = await build(tmp_path)

    await bee.controller.ask("First question")
    await bee.controller.ask("Second question")

    assert [(entry.role, entry.text) for entry in bee.client.turns[1]["history"]] == [
        ("user", "First question"),
        ("assistant", ""),
    ]


async def test_the_notes_toggle_keeps_the_context_empty(tmp_path):
    bee = await build(tmp_path, use_notes=False)
    bee.controller.start_watching()
    bee.store.add_note("Editing the budget")

    await bee.controller.ask("What am I doing?")

    assert bee.client.turns[0]["context"] == {"summary": "", "notes": [], "pinned": []}


async def test_asking_while_a_turn_runs_is_refused(tmp_path):
    release = asyncio.Event()

    async def script(client, turn, cancel):
        await release.wait()
        return TurnResult(turn_id="turn-1", text="one")

    bee = await build(tmp_path, script=script)
    first = asyncio.ensure_future(bee.controller.ask("first"))
    await wait_until(lambda: bee.controller.busy)

    await bee.controller.ask("second")
    release.set()
    await asyncio.wait_for(first, 2.0)

    assert len(bee.client.turns) == 1
    assert any("One request at a time" in text for text in bee.view.notices)


async def test_a_biflok_failure_is_shown_and_not_raised(tmp_path):
    async def script(client, turn, cancel):
        raise BiflokError("the socket went away")

    bee = await build(tmp_path, script=script)

    await bee.controller.ask("hello?")

    assert any("Biflok: BiflokError" in text for text in bee.view.notices)
    assert bee.controller.error is not None
    assert bee.controller.busy is False


# -- Actions: gate, then input, then settle, then the fresh frame ---------------------------


async def test_an_allowed_click_is_run_and_recorded_by_the_fake_platform(tmp_path):
    script = answer("desktop.click", {"x": 600, "y": 400}, why="Open Downloads")
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Open Downloads")

    result = script.results[0]
    assert result.ok is True
    assert result.error is None
    assert result.frame.startswith("data:image/jpeg;base64,")
    moves = bee.platform.events_of("move")
    assert (moves[-1].x, moves[-1].y) == (600.0, 400.0)
    assert [(event.button, event.pressed) for event in bee.platform.events_of("button")] == [
        ("left", True),
        ("left", False),
    ]
    assert bee.view.action_lines == ["→ click (600,400): Open Downloads"]
    assert Mode.DRIVING in bee.view.modes
    assert bee.clock.now >= 0.3  # the settle window ran before the frame was taken


def test_a_local_address_gets_the_home_folder(monkeypatch, tmp_path):
    from biflok_desktop_bee import controller as controller_module

    monkeypatch.setenv("HOME", str(tmp_path))
    assert controller_module.with_home("file://~/a b.html") == f"file://{tmp_path}/a%20b.html"
    assert controller_module.with_home("~/a.html") == "~/a.html"


async def test_let_it_drive_off_refuses_the_action_and_touches_nothing(tmp_path):
    script = answer("desktop.click", {"x": 600, "y": 400})
    bee = await build(tmp_path, script=script)

    await bee.controller.ask("Open Downloads")

    result = script.results[0]
    assert result.ok is False
    assert result.error == REASON_ACTIONS_OFF
    assert bee.platform.events == []
    assert any("Refused" in text for text in bee.view.notices)


async def test_a_private_window_is_never_acted_on(tmp_path):
    script = answer("desktop.click", {"x": 600, "y": 400})
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)
    bee.platform.set_active_window(
        WindowInfo(app="org.keepassxc.KeePassXC", title="Passwords.kdbx")
    )

    await bee.controller.ask("Click the password field")

    assert script.results[0].ok is False
    assert script.results[0].error == REASON_PRIVATE_CLASS
    assert bee.platform.events == []


# -- The private window (06 §6.3) ------------------------------------------------------------


async def test_a_blocklisted_window_sends_the_placeholder_and_not_the_real_frame(tmp_path):
    """06 §6.3: with KeePassXC focused, `turn.start` carries the placeholder, never the screen."""
    capture = FakeCapture()
    bee = await build(tmp_path, capture=capture)
    real = bee.platform.latest_frame()
    placeholder = placeholder_jpeg(real)
    bee.platform.set_active_window(
        WindowInfo(app="org.keepassxc.KeePassXC", title="Passwords.kdbx")
    )

    await bee.controller.ask("What is on my screen?")

    sent = data_url_bytes(bee.client.turns[0]["frame"])
    assert sent == placeholder  # the placeholder `capture.py` draws, byte for byte...
    assert sent != real.jpeg  # ...and not one pixel of the window
    assert capture.private is True  # the pipeline was told to stop reading pixels
    assert PRIVATE_WINDOW_TEXT in bee.view.notices  # and the overlay says so


async def test_a_private_title_pattern_hides_the_frame_too(tmp_path):
    """06 §6.3's title regexes count as well as its window classes."""
    script = answer("desktop.click", {"x": 600, "y": 400})
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)
    real = bee.platform.latest_frame()
    bee.platform.set_active_window(
        WindowInfo(app="firefox", title="Mozilla Firefox (Private Browsing)")
    )

    await bee.controller.ask("What am I looking at?")

    assert data_url_bytes(bee.client.turns[0]["frame"]) == placeholder_jpeg(real)
    assert PRIVATE_WINDOW_TEXT in bee.view.notices
    assert script.results[0].error == REASON_PRIVATE_TITLE  # and the gate says why


async def test_the_action_result_frame_is_the_placeholder_in_a_private_window(tmp_path):
    """The other frame that leaves the machine: `action.result` (02, 06 §6.3)."""
    script = answer("desktop.click", {"x": 600, "y": 400})
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)
    bee.platform.set_active_window(WindowInfo(app="bitwarden", title="Vault"))

    await bee.controller.ask("Click it")

    result = script.results[0]
    assert result.ok is False  # the gate refuses there (06 §6.2 item 2)
    assert result.error == REASON_PRIVATE_CLASS
    assert data_url_bytes(result.frame) == placeholder_jpeg(bee.platform.latest_frame())


async def test_the_screen_shows_again_when_the_private_window_goes_away(tmp_path):
    capture = FakeCapture()
    bee = await build(tmp_path, capture=capture)
    bee.platform.set_active_window(WindowInfo(app="1password", title="Vault"))
    await bee.controller.ask("first")

    bee.platform.set_active_window(WindowInfo(app="org.kde.dolphin", title="Home"))
    real = bee.platform.latest_frame()
    hidden = placeholder_jpeg(real)

    await bee.controller.ask("second")

    assert data_url_bytes(bee.client.turns[1]["frame"]) == real.jpeg
    assert data_url_bytes(bee.client.turns[1]["frame"]) != hidden
    assert capture.calls == [True, False]  # told to hide, then told it may look again


async def test_a_click_inside_the_overlay_is_refused(tmp_path):
    script = answer("desktop.click", {"x": DEFAULT_OVERLAY_RECT.x + 10, "y": DEFAULT_OVERLAY_RECT.y + 10})
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Click the overlay")

    assert script.results[0].error == REASON_OVERLAY
    assert bee.platform.events == []


async def test_a_declined_action_is_not_run_and_the_card_saw_the_target(tmp_path):
    confirmer = FakeConfirmer(answer=False)
    script = answer(
        "desktop.type_submit", {"text": "hello"}, why="send the message", needs_confirmation=True
    )
    bee = await build(tmp_path, script=script, confirmer=confirmer)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Send the message")

    result = script.results[0]
    assert result.ok is False
    # 02: a denial is `ok:false, note:"user declined"` — `error` is for real failures only.
    assert result.note == DECLINED_NOTE == "user declined"
    assert result.error is None
    assert bee.platform.events == []
    assert any(DECLINED_REASON in text for text in bee.view.notices)
    prompt = confirmer.prompts[0]
    assert prompt.tool == "desktop.type_submit"
    assert prompt.detail == '→ type_submit "hello": send the message'
    assert prompt.why == "this types the text and then presses Return"
    assert prompt.frame_jpeg is not None


# -- The wire shape the server matches on (02, `server/biflok/desktop/`) ---------------------

#: Where the server lives next to this client in the repository.
SERVER_DESKTOP = Path(__file__).resolve().parents[2] / "server" / "biflok" / "desktop"


def server_declined_note() -> str:
    """The exact note the server matches on, read out of the server's own source.

    The server cannot be imported from here (its dependencies are not the client's), so the
    constant is parsed from `server/biflok/desktop/tools.py` with `ast`; the two conditions that
    use it are replayed below. A change on either side of the wire fails this test.
    """
    tree = ast.parse((SERVER_DESKTOP / "tools.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "DECLINED" for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError("server/biflok/desktop/tools.py has no DECLINED constant")


def sessions_counts_the_decline(message: protocol.ActionResult, declined: str) -> bool:
    """`sessions.DesktopSession.deliver_action_result`: the rule behind `declined`."""
    return (not message.ok) and message.note == declined


def tools_fingerprints_the_decline(result: protocol.ActionResult, declined: str) -> bool:
    """`tools.DesktopToolset.act`: the rule that stops the model retrying the same call."""
    note = (result.note or "")[:500]  # `_words` bounds the note to MAX_RESULT_TEXT
    return (not result.ok) and note.casefold() == declined.casefold()


async def test_the_denial_is_the_note_the_server_counts_and_fingerprints(tmp_path):
    """The controller's own `ActionResult`, fed to both conditions the server applies."""
    confirmer = FakeConfirmer(answer=False)
    script = answer("desktop.click", {"x": 600, "y": 400}, needs_confirmation=True)
    bee = await build(tmp_path, script=script, confirmer=confirmer)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Click it")

    result = script.results[0]
    declined = server_declined_note()
    assert declined == "user declined"  # the constant the server keeps, unchanged
    assert sessions_counts_the_decline(result, declined) is True  # desktop_sessions.declined += 1
    assert tools_fingerprints_the_decline(result, declined) is True  # no retry of this call
    # And the shape is 02's, exactly: a denial says nothing in `error`.
    assert (result.ok, result.error, result.note) == (False, None, "user declined")


async def test_an_allowed_confirmation_runs_the_action(tmp_path):
    confirmer = FakeConfirmer(answer=True)
    script = answer(
        "desktop.type_submit", {"text": "Hej æøå"}, needs_confirmation=True
    )
    bee = await build(tmp_path, script=script, confirmer=confirmer)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Type and send")

    assert script.results[0].ok is True
    keys = bee.platform.events_of("key")
    assert keys and keys[-2].pressed is True  # Return goes down...
    assert keys[-1].pressed is False  # ...and comes back up


async def test_without_a_confirmation_card_the_action_is_refused(tmp_path):
    script = answer("desktop.click", {"x": 600, "y": 400}, needs_confirmation=True)
    bee = await build(tmp_path, script=script, confirmer=None)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Click it")

    assert script.results[0].ok is False
    assert bee.platform.events == []


# -- The gate is asked again after the card (06 §6.2, 04 §4.5) ------------------------------


class ChangingConfirmer(FakeConfirmer):
    """A confirmation card that changes the desktop while it is up (a 60 s wait, in one line)."""

    def __init__(self, answer: bool = True) -> None:
        super().__init__(answer=answer)
        self.changes: list = []

    async def confirm(self, prompt: ActionPrompt) -> bool:
        allowed = await super().confirm(prompt)
        for change in self.changes:
            change()
        return allowed


async def test_a_private_window_that_appears_while_the_card_is_up_refuses_the_action(tmp_path):
    """Defect 4: the decision was made, the card waited, then the world changed."""
    confirmer = ChangingConfirmer()
    script = answer("desktop.click", {"x": 600, "y": 400}, needs_confirmation=True)
    bee = await build(tmp_path, script=script, confirmer=confirmer)
    bee.controller.set_allow_actions(True)
    confirmer.changes.append(
        lambda: bee.platform.set_active_window(
            WindowInfo(app="org.keepassxc.KeePassXC", title="Passwords.kdbx")
        )
    )

    await bee.controller.ask("Click the field")

    result = script.results[0]
    assert result.ok is False
    assert result.error == REASON_PRIVATE_CLASS  # the gate's answer, not a stale yes
    assert bee.platform.events == []  # nothing was clicked under the password manager
    assert confirmer.prompts  # the card really was shown first


async def test_a_lock_while_the_card_is_up_refuses_the_action(tmp_path):
    """The same gap, closed for 06 §6.2 item 1's other reasons."""
    confirmer = ChangingConfirmer()
    script = answer("desktop.click", {"x": 600, "y": 400}, needs_confirmation=True)
    bee = await build(tmp_path, script=script, confirmer=confirmer)
    bee.controller.set_allow_actions(True)
    confirmer.changes.append(lambda: bee.controller.set_screen_locked(True))

    await bee.controller.ask("Click it")

    assert script.results[0].ok is False
    assert script.results[0].error == REASON_SCREEN_LOCKED
    assert bee.platform.events == []


async def test_the_card_that_would_still_be_allowed_still_runs_the_action(tmp_path):
    """The re-gate is not a second card: an unchanged world lets the answered action through."""
    confirmer = ChangingConfirmer()
    script = answer("desktop.type_submit", {"text": "hello"}, needs_confirmation=True)
    bee = await build(tmp_path, script=script, confirmer=confirmer)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Send it")

    assert script.results[0].ok is True
    assert len(confirmer.prompts) == 1  # asked once, not again after the card
    assert bee.platform.events_of("key")  # and the Return really went out


async def test_the_fifteen_step_question_is_asked_once_per_turn(tmp_path):
    confirmer = FakeConfirmer(answer=True)

    async def script(client, turn, cancel):
        for index in range(STEP_PROMPT_AFTER + 1):
            await turn["on_action"](
                action("desktop.click", {"x": 600, "y": 400}, request_id=f"action-{index}")
            )
        return TurnResult(turn_id="turn-1", text="clicked a lot")

    bee = await build(tmp_path, script=script, confirmer=confirmer)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("click many times")

    prompts = [prompt.why for prompt in confirmer.prompts]
    assert prompts == [CONFIRM_STEPS.format(count=STEP_PROMPT_AFTER)]


async def test_a_turn_without_frames_fails_cleanly(tmp_path):
    script = answer("desktop.look")
    bee = await build(tmp_path, script=script)
    await bee.platform.stop()  # no frames any more: an `action.result` needs one

    await bee.controller.ask("look at the screen")

    assert any("failed locally" in text for text in bee.view.notices)
    assert bee.controller.busy is False


async def test_a_typing_failure_does_not_quote_the_text(tmp_path):
    script = answer("desktop.type", {"text": "Hej æøå \U0001f600"})
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)
    # Nothing can type a 4-byte emoji as a keysym: the input module refuses the whole text.
    async def refuse(text: str) -> None:
        raise ValueError("no keysym")

    bee.controller.input.type_text = refuse  # type: ignore[method-assign]

    await bee.controller.ask("type it")

    result = script.results[0]
    assert result.ok is False
    assert "Hej" not in (result.error or "")
    assert result.error == "the input did not accept the action (ValueError)"


# -- `desktop.ask_user`: the question card (02's tool table, defect 5) -----------------------


def ask_user(question: str = "Which folder?", request_id: str = "action-ask") -> protocol.ActionRequest:
    """One `desktop.ask_user` request, as the server sends it while "Let it drive" is off."""
    return action("desktop.ask_user", {"question": question}, request_id=request_id)


async def test_ask_user_answers_with_what_the_user_sent(tmp_path):
    asker = FakeAsker("the Downloads folder")
    results: list[protocol.ActionResult] = []

    async def script(client, turn, cancel):
        results.append(await turn["on_action"](ask_user()))
        return TurnResult(turn_id="turn-1", text="Thanks.")

    bee = await build(tmp_path, script=script, asker=asker)

    await bee.controller.ask("Ask me where to put it")

    assert asker.questions == ["Which folder?"]  # the card got the model's own question
    result = results[0]
    assert result.ok is True
    assert result.note == "the Downloads folder"  # 02: the answer is the result's note
    assert result.error is None
    assert result.frame.startswith("data:image/jpeg;base64,")
    assert bee.platform.events == []  # asking is not acting (06 §6.1: no "Let it drive" needed)


async def test_ask_user_cancelled_answers_no_and_says_so(tmp_path):
    asker = FakeAsker(None)
    results: list[protocol.ActionResult] = []

    async def script(client, turn, cancel):
        results.append(await turn["on_action"](ask_user()))
        return TurnResult(turn_id="turn-1", text="Never mind.")

    bee = await build(tmp_path, script=script, asker=asker)

    await bee.controller.ask("Ask me")

    result = results[0]
    assert result.ok is False
    assert result.note == ASK_CANCELLED_NOTE == "user cancelled"
    assert result.error is None  # a cancelled question is not a failure
    assert bee.platform.events == []


async def test_ask_user_that_nobody_answered_times_out(tmp_path):
    asker = FakeAsker(None, timed_out=True)
    results: list[protocol.ActionResult] = []

    async def script(client, turn, cancel):
        results.append(await turn["on_action"](ask_user()))
        return TurnResult(turn_id="turn-1", text="Nobody answered.")

    bee = await build(tmp_path, script=script, asker=asker)

    await bee.controller.ask("Ask me")

    result = results[0]
    assert result.ok is False
    assert result.note == ASK_TIMEOUT_NOTE  # not "the user cancelled": nobody cancelled it
    assert result.error is None
    assert bee.controller.busy is False  # and the turn is over, not wedged


async def test_without_a_question_card_ask_user_fails_closed(tmp_path):
    results: list[protocol.ActionResult] = []

    async def script(client, turn, cancel):
        results.append(await turn["on_action"](ask_user()))
        return TurnResult(turn_id="turn-1", text="Asked nothing.")

    bee = await build(tmp_path, script=script, asker=None)

    await bee.controller.ask("Ask me")

    result = results[0]
    assert result.ok is False
    assert result.note == ASK_UNAVAILABLE_REASON  # no invented answer, and no crash
    assert result.error is None


async def test_ask_user_is_refused_while_the_screen_is_locked(tmp_path):
    asker = FakeAsker("yes")
    results: list[protocol.ActionResult] = []

    async def script(client, turn, cancel):
        results.append(await turn["on_action"](ask_user()))
        return TurnResult(turn_id="turn-1", text="Locked.")

    bee = await build(tmp_path, script=script, asker=asker)
    bee.controller.set_screen_locked(True)

    await bee.controller.ask("Ask me")

    assert results[0].ok is False
    assert results[0].error == REASON_SCREEN_LOCKED
    assert asker.questions == []  # the card was never even shown


# -- The kill switch (06 §6.1) --------------------------------------------------------------


async def test_stop_cancels_the_turn_releases_keys_and_refuses_the_rest(tmp_path):
    results: list[protocol.ActionResult] = []

    async def script(client, turn, cancel):
        await bee.controller.input.key_down("ctrl+t")  # held through the whole STOP
        await cancel.wait()
        results.append(await turn["on_action"](action("desktop.click", {"x": 100, "y": 100})))
        return TurnResult(turn_id="turn-1", text="", stopped="cancelled")

    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)
    turn = asyncio.ensure_future(bee.controller.ask("hold ctrl and t"))
    await wait_until(lambda: bee.controller.input.holding)

    await bee.controller.stop()
    await asyncio.wait_for(turn, 2.0)

    assert bee.client.cancelled == 1
    assert bee.controller.input.holding is False
    keys = bee.platform.events_of("key")
    assert [event.pressed for event in keys] == [True, True, False, False]
    assert results[0].ok is False
    assert results[0].error == REASON_CANCELLED
    assert STOPPED_TEXT in bee.view.notices
    assert Mode.IDLE is bee.controller.mode


async def test_a_stop_leaves_one_stopped_line_and_ends_the_turn(tmp_path):
    async def script(client, turn, cancel):
        await cancel.wait()
        return TurnResult(turn_id="turn-1", text="", stopped="cancelled")

    bee = await build(tmp_path, script=script)
    turn = asyncio.ensure_future(bee.controller.ask("do something long"))
    await wait_until(lambda: bee.controller.busy)

    await bee.controller.stop()
    await asyncio.wait_for(turn, 2.0)

    assert bee.view.notices.count(STOPPED_TEXT) == 1
    assert bee.view.busy == [True, False]


async def test_stop_with_no_turn_is_harmless(tmp_path):
    bee = await build(tmp_path)

    await bee.controller.stop()

    assert bee.controller.busy is False
    assert bee.controller.input.holding is False
    assert bee.client.cancelled == 1


async def test_the_stop_hotkey_is_the_same_kill_switch(tmp_path):
    async def script(client, turn, cancel):
        await cancel.wait()
        return TurnResult(turn_id="turn-1", text="", stopped="cancelled")

    bee = await build(tmp_path, script=script)
    bee.controller.bind_hotkeys()
    turn = asyncio.ensure_future(bee.controller.ask("do something"))
    await wait_until(lambda: bee.controller.busy)

    bee.platform.press_hotkey("stop")
    await asyncio.wait_for(turn, 2.0)

    assert bee.client.cancelled == 1
    assert STOPPED_TEXT in bee.view.notices


async def test_the_watch_and_overlay_hotkeys_reach_the_controller(tmp_path):
    bee = await build(tmp_path)
    bee.controller.bind_hotkeys()

    bee.platform.press_hotkey("watch")
    await asyncio.sleep(0)
    assert bee.controller.watching is True

    bee.platform.press_hotkey("overlay")
    await asyncio.sleep(0)
    assert bee.view.toggles == 1

    bee.platform.press_hotkey("ask")
    await asyncio.sleep(0)
    assert bee.view.focused == 1


# -- Notes: the session, the task note and the observer seam --------------------------------


async def test_watching_opens_a_note_session_and_starts_the_observer(tmp_path):
    observer = FakeObserver()
    bee = await build(tmp_path, observer=observer)

    bee.controller.start_watching()

    assert bee.store.current_session() is not None
    assert observer.names == ["start"]
    assert bee.controller.mode is Mode.WATCHING
    assert bee.view.states[-1].watching is True

    bee.controller.stop_watching()

    assert bee.store.current_session() is None
    assert observer.names == ["start", "stop"]
    assert bee.controller.mode is Mode.IDLE


async def test_a_driving_turn_pauses_the_observer_and_writes_one_task_note(tmp_path):
    observer = FakeObserver()
    script = answer("desktop.click", {"x": 600, "y": 400}, why="Open Downloads")
    bee = await build(tmp_path, script=script, observer=observer)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Open Downloads")

    assert observer.calls[0] == ("pause",)
    assert ("resume",) in observer.calls
    assert ("note_task_turn", "Open Downloads", "Done.") in observer.calls
    assert bee.store.notes() == []  # the observer owns the store: no second note here


async def test_without_an_observer_the_task_note_is_written_here(tmp_path):
    script = answer("desktop.click", {"x": 600, "y": 400}, why="Open Downloads")
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Open Downloads")

    notes = bee.store.notes()
    assert [note.source for note in notes] == [SOURCE_TASK]
    assert notes[0].text == "Did: Open Downloads → Done."


async def test_a_turn_that_only_answered_writes_no_task_note(tmp_path):
    async def script(client, turn, cancel):
        return TurnResult(turn_id="turn-1", text="You are reading a plan.")

    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("What am I reading?")

    assert bee.store.notes() == []


async def test_an_async_observer_hook_is_awaited(tmp_path):
    seen: list[str] = []

    class AsyncObserver(FakeObserver):
        async def start(self) -> None:
            seen.append("start")

    bee = await build(tmp_path, observer=AsyncObserver())

    bee.controller.start_watching()
    await asyncio.sleep(0)

    assert seen == ["start"]


# -- Modes: pause, reconnect and the rest of the state -------------------------------------


async def test_pause_refuses_actions_until_it_is_resumed(tmp_path):
    script = answer("desktop.click", {"x": 600, "y": 400})
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)

    bee.controller.pause()

    assert bee.controller.state.paused is True
    assert bee.controller.pause_deadline is not None
    await bee.controller.ask("Click it")
    assert script.results[0].error == REASON_PAUSED

    bee.controller.resume()

    assert bee.controller.state.paused is False
    assert bee.controller.pause_deadline is None
    await bee.controller.ask("Click it again")
    assert script.results[1].ok is True


async def test_the_pause_ends_by_itself(tmp_path):
    bee = await build(tmp_path)

    bee.controller.pause(minutes=0.0005)  # 30 ms
    assert bee.controller.state.paused is True

    await wait_until(lambda: not bee.controller.state.paused, timeout=2.0)


async def test_the_observers_own_pause_is_not_the_users_pause(tmp_path):
    observer = FakeObserver()
    bee = await build(tmp_path, observer=observer)

    observer.pause()

    assert bee.controller.state.paused is False  # the user did not pause the app...
    assert bee.controller.state.notes_paused is True  # ...but the notes are paused


async def test_a_driving_turn_pauses_the_notes_but_not_the_app(tmp_path):
    observer = FakeObserver()
    release = asyncio.Event()

    async def script(client, turn, cancel):
        await release.wait()
        return TurnResult(turn_id="turn-1", text="done")

    bee = await build(tmp_path, script=script, observer=observer)
    bee.controller.set_allow_actions(True)
    turn = asyncio.ensure_future(bee.controller.ask("do it"))
    await wait_until(lambda: bee.controller.busy)

    state = bee.controller.state
    assert state.mode is Mode.DRIVING
    assert state.paused is False
    assert state.notes_paused is True

    release.set()
    await asyncio.wait_for(turn, 2.0)
    assert bee.controller.state.notes_paused is False


async def test_a_locked_screen_refuses_actions(tmp_path):
    from biflok_desktop_bee.safety import REASON_SCREEN_LOCKED

    script = answer("desktop.click", {"x": 600, "y": 400})
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)
    bee.controller.set_screen_locked(True)

    await bee.controller.ask("click")

    assert script.results[0].error == REASON_SCREEN_LOCKED


async def test_reconnect_builds_a_fresh_client_through_the_factory(tmp_path):
    platform = FakePlatform()
    await platform.start(None)
    first = FakeClient()
    second = FakeClient()
    built: list[FakeClient] = []

    def factory() -> FakeClient:
        built.append(second)
        return second

    controller = SessionController(
        platform=platform,
        client=first,
        client_factory=factory,
        store=NotesStore(tmp_path / "notes.db"),
        view=RecordingView(),
        connect_timeout=0.1,
    )

    await controller.reconnect()

    assert built == [second]
    assert first.closed is True
    assert second.started == 1
    assert controller.error is None


async def test_reconnect_without_a_factory_leaves_an_open_session_alone(tmp_path):
    bee = await build(tmp_path)
    bee.view.notices.clear()

    await bee.controller.reconnect()

    assert bee.client.closed is False
    assert "already open" in bee.view.notices[-1]


async def test_without_a_client_the_state_says_so(tmp_path):
    platform = FakePlatform()
    await platform.start(None)
    view = RecordingView()
    controller = SessionController(platform=platform, view=view, store=None)

    await controller.start()
    await controller.ask("anyone there?")

    assert controller.state.error == NO_CONNECTION_TEXT
    assert view.notices[0] == NO_CONNECTION_TEXT
    assert view.notices[-1] == NO_CONNECTION_TEXT


async def test_the_state_is_a_snapshot_the_widgets_can_draw(tmp_path):
    bee = await build(tmp_path)
    bee.controller.set_allow_actions(True)
    bee.controller.start_watching()

    state = bee.controller.state

    assert isinstance(state, ControllerState)
    assert state.mode is Mode.WATCHING
    assert state.watching is True
    assert state.allow_actions is True
    assert state.connected is True
    assert state.last_note_at is None


async def test_closing_stops_watching_and_releases_the_session(tmp_path):
    observer = FakeObserver()
    bee = await build(tmp_path, observer=observer)
    bee.controller.start_watching()

    await bee.controller.close()

    assert bee.controller.watching is False
    assert "stop" in observer.names
    assert bee.client.closed is True
    assert bee.store.current_session() is None


async def test_a_view_that_raises_does_not_break_a_turn(tmp_path):
    class BrokenView(RecordingView):
        def set_state(self, state):
            raise RuntimeError("the widget is gone")

    bee = await build(tmp_path)
    bee.controller.bind_view(BrokenView())

    await bee.controller.ask("still works?")

    assert bee.client.turns  # the turn ran even though the view is broken


async def test_a_null_view_is_the_default():
    controller = SessionController()

    assert isinstance(controller.view, NullView)
    assert controller.state.mode is Mode.IDLE
    assert controller.state.error is None


# -- Units: the settle window, the action line, the frames ---------------------------------


class StepPlatform:
    """A platform whose frame changes and then stops, or never stops."""

    def __init__(self, hashes: list[int]) -> None:
        self.hashes = hashes
        self.calls = 0

    def latest_frame(self) -> Frame:
        value = self.hashes[min(self.calls, len(self.hashes) - 1)]
        self.calls += 1
        return Frame(
            jpeg=b"\xff\xd8jpeg",
            dhash=value,
            timestamp=float(self.calls),
            meta=FrameMeta(screen_width=1280, screen_height=720),
        )


async def test_settle_waits_for_the_screen_to_stop_changing():
    clock = FakeClock()
    platform = StepPlatform([0b1111, 0b0000, 0b0000, 0b0000])

    frame = await settle_frame(platform, sleep=clock.sleep, clock=clock)

    assert frame is not None
    assert clock.now >= 0.3
    assert platform.calls >= 3


async def test_settle_does_not_take_the_frame_from_before_the_action_for_a_still_screen():
    """Capture is slower than the poll: the same frame seen twice is not a settled screen."""
    clock = FakeClock()

    class SlowCapture:
        def latest_frame(self) -> Frame:
            tick = int(clock.now / 0.5)  # 2 fps; the action's effect shows from tick 1 on
            return Frame(
                jpeg=b"\xff\xd8jpeg",
                dhash=0xFFFF if tick == 0 else 0x0000,
                timestamp=float(tick),
                meta=FrameMeta(screen_width=1280, screen_height=720),
            )

    frame = await settle_frame(SlowCapture(), sleep=clock.sleep, clock=clock)

    assert frame is not None and frame.dhash == 0x0000
    assert clock.now < 1.5


@pytest.mark.parametrize(("age", "stuck"), [(0.0, False), (60.0, True)])
async def test_an_action_result_says_when_the_picture_is_old(age, stuck):
    from biflok_desktop_bee.capture import private_frame

    meta = FrameMeta(screen_width=1280, screen_height=720)
    frame = private_frame(meta, timestamp=time.monotonic() - age)
    platform = FakePlatform()
    platform.latest_frame = lambda: frame  # type: ignore[method-assign]
    clock = FakeClock()
    controller = SessionController(platform=platform, sleep=clock.sleep, clock=clock)
    request = protocol.ActionRequest(id="a1", re="t1", tool="desktop.look")

    result = await controller._fresh_result(request, ok=True)

    assert ("screen capture is stuck" in (result.note or "")) is stuck


async def test_settle_gives_up_after_the_longest_wait():
    clock = FakeClock()
    platform = StepPlatform([0xFFFF if index % 2 else 0x0000 for index in range(1000)])

    frame = await settle_frame(platform, sleep=clock.sleep, clock=clock)

    assert frame is not None
    assert clock.now >= 1.5
    assert platform.calls < 1000


async def test_settle_without_a_platform_is_no_frame():
    assert await settle_frame(None) is None


@pytest.mark.parametrize(
    ("tool", "args", "why", "expected"),
    [
        ("desktop.click", {"x": 640, "y": 360}, "Open Downloads",
         "→ click (640,360): Open Downloads"),
        ("desktop.move", {"x": 12.6, "y": 7.2}, None, "→ move (13,7)"),
        ("desktop.drag", {"x1": 1, "y1": 2, "x2": 3, "y2": 4}, None,
         "→ drag (1,2) → (3,4)"),
        ("desktop.key", {"keys": "ctrl+t"}, "new tab", "→ key ctrl+t: new tab"),
        ("desktop.type", {"text": "hello"}, None, '→ type "hello"'),
        ("desktop.wait", {"seconds": 2}, None, "→ wait"),
        ("desktop.look", {}, None, "→ look"),
    ],
)
def test_the_action_line_is_the_shape_04_4_5_writes(tool, args, why, expected):
    request = action(tool, args, why=why)

    assert describe_action(request) == expected


def test_a_long_typed_text_is_shortened_in_the_action_line():
    line = describe_action(action("desktop.type", {"text": "x" * 200}))

    assert len(line) < 60
    assert line.endswith('…"')


def test_a_frame_becomes_the_protocol_data_url():
    frame = Frame(
        jpeg=b"\xff\xd8small",
        dhash=0,
        timestamp=0.0,
        meta=FrameMeta(screen_width=1280, screen_height=720),
    )

    url = frame_data_url(frame)

    assert url is not None
    assert url.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == b"\xff\xd8small"
    assert frame_data_url(None) is None


def test_a_frame_over_the_protocol_limit_is_dropped():
    frame = Frame(
        jpeg=b"\x00" * (protocol.FRAME_MAX_BYTES + 1),
        dhash=0,
        timestamp=0.0,
        meta=FrameMeta(screen_width=1280, screen_height=720),
    )

    assert frame_data_url(frame) is None


def test_the_task_note_is_one_line_and_points_at_the_reply():
    assert task_note_text("Open   Downloads\nplease", "Done.\nThen more") == (
        "Did: Open Downloads please → Done. Then more"
    )
    assert task_note_text("Do it", "") == "Did: Do it"


async def test_the_controller_logs_no_frame_and_no_typed_text(tmp_path, caplog):
    script = answer("desktop.type", {"text": "private-ish words"})
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)

    with caplog.at_level(logging.DEBUG, logger="biflok_desktop_bee"):
        await bee.controller.ask("type it")

    assert "data:image" not in caplog.text
    assert "private-ish words" not in caplog.text


# -- The app's own wiring, end to end against a fake server ---------------------------------

WELCOME = {
    "type": "welcome",
    "session": "3f6f1c2a-0000-4000-8000-000000000020",
    "bee": {"id": "desktop", "name": "Desktop"},
    "settings": {"max_steps": 25, "observe_min_seconds": 20, "confirm_tools": []},
}


class FakeBiflokServer:
    """An in-process `/v1/desktop` server: `hello` → `welcome`, then the scripted turn."""

    def __init__(self, script=None) -> None:
        self.script = script
        self.received: list[protocol.ClientMessage] = []
        self.url = ""
        self._server: Server | None = None

    async def __aenter__(self):
        self._logger = logging.getLogger(f"tests.db20-server.{id(self)}")
        self._logger.propagate = False
        self._server = await serve(
            self._handle,
            "127.0.0.1",
            0,
            ping_interval=None,
            max_size=protocol.MESSAGE_MAX_BYTES,
            logger=self._logger,
        )
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/v1/desktop"
        return self

    async def __aexit__(self, *_exception: object) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, connection: ServerConnection) -> None:
        greeted = False
        try:
            while True:
                message = protocol.parse_client_message(await connection.recv())
                if not greeted:
                    if not isinstance(message, protocol.Hello):
                        return
                    greeted = True
                    await connection.send(json.dumps(WELCOME))
                    continue
                self.received.append(message)
                if self.script is not None:
                    result = self.script(connection, message)
                    if asyncio.iscoroutine(result):
                        await result
        except ConnectionClosed:
            return

    def sent(self, message_type: str) -> list[protocol.ClientMessage]:
        return [message for message in self.received if message.type == message_type]


@pytest.fixture(scope="module")
def application():
    """The one `QApplication` the real overlay needs."""
    return bee_app.create_application(["biflok-desktop-bee-tests"])


async def wire_end_to_end(tmp_path, application, server: FakeBiflokServer):
    """The app's real wiring over the fake server: real client, real overlay, fake platform."""
    platform = FakePlatform()
    await platform.start(None)
    store = NotesStore(tmp_path / "notes.db")
    client = BiflokClient(server.url, TOKEN, request_timeout=5.0, connect_timeout=5.0)
    overlay = bee_app.Overlay()
    overlay.show()
    wiring = bee_app.build_wiring(
        platform=platform,
        config=Config(confirm_actions=True),
        client=client,
        store=store,
        overlay=overlay,
        tray=None,
        observer=None,
    )
    await wiring.controller.start()
    return SimpleNamespace(wiring=wiring, platform=platform, overlay=overlay, client=client)


async def test_the_fake_platform_answers_a_question_with_a_streamed_reply(
    tmp_path, application
):
    async def script(connection, message):
        if message.type == "turn.start":
            for chunk in ("You have a ", "**fake** ", "desktop open."):
                await connection.send(
                    json.dumps({"type": "turn.delta", "re": message.id, "text": chunk})
                )
            await connection.send(
                json.dumps(
                    {
                        "type": "turn.reply",
                        "re": message.id,
                        "text": "You have a **fake** desktop open.",
                        "stopped": None,
                        "steps": 0,
                        "audio_url": None,
                    }
                )
            )

    async with FakeBiflokServer(script) as server:
        bee = await wire_end_to_end(tmp_path, application, server)
        try:
            bee.overlay.submitted.emit("What is on my screen?")
            await wait_until(
                lambda: "fake" in bee.overlay.transcript_view.toPlainText()
            )

            text = bee.overlay.transcript_view.toPlainText()
            assert "What is on my screen?" in text
            # The transcript is markdown-lite: the asterisks became bold, not text.
            assert "You have a fake desktop open." in text
            start = server.sent("turn.start")[0]
            assert start.allow_actions is False
            assert start.frame is not None
            assert bee.wiring.controller.busy is False
        finally:
            await bee.wiring.controller.close()


async def test_let_it_drive_lets_the_fake_server_click_the_fake_screen(tmp_path, application):
    turns: list[str] = []

    async def script(connection, message):
        if message.type == "turn.start":
            turns.append(message.id)
            await connection.send(
                json.dumps({"type": "turn.delta", "re": message.id, "text": "Clicking. "})
            )
            await connection.send(
                json.dumps(
                    {
                        "type": "action.request",
                        "id": "action-1",
                        "re": message.id,
                        "tool": "desktop.click",
                        "args": {"x": 180, "y": 182},
                        "why": "Open Files",
                    }
                )
            )
        elif message.type == "action.result":
            await connection.send(
                json.dumps(
                    {
                        "type": "turn.reply",
                        "re": turns[-1],
                        "text": "Opened Files.",
                        "stopped": None,
                        "steps": 1,
                        "audio_url": None,
                    }
                )
            )

    async with FakeBiflokServer(script) as server:
        bee = await wire_end_to_end(tmp_path, application, server)
        try:
            bee.overlay.drive_toggle.setChecked(True)  # the "Let it drive" switch
            await asyncio.sleep(0)
            assert bee.wiring.controller.allow_actions is True

            bee.overlay.submitted.emit("Open the Files window")
            await wait_until(lambda: "Opened Files." in bee.overlay.transcript_view.toPlainText())

            moves = bee.platform.events_of("move")
            assert (moves[-1].x, moves[-1].y) == (180.0, 182.0)
            assert [(event.button, event.pressed) for event in bee.platform.events_of("button")] == [
                ("left", True),
                ("left", False),
            ]
            result = server.sent("action.result")[0]
            assert result.ok is True
            assert result.frame.startswith("data:image/jpeg;base64,")
            assert server.sent("turn.start")[0].allow_actions is True
        finally:
            await bee.wiring.controller.close()


async def test_the_confirm_card_allows_one_action_and_denies_the_next(tmp_path, application):
    turns: list[str] = []

    async def script(connection, message):
        if message.type == "turn.start":
            turns.append(message.id)
            await connection.send(
                json.dumps(
                    {
                        "type": "action.request",
                        "id": "action-1",
                        "re": message.id,
                        "tool": "desktop.click",
                        "args": {"x": 200, "y": 200},
                        "why": "Close the dialog",
                        "needs_confirmation": True,
                    }
                )
            )
        elif message.type == "action.result" and message.re == "action-1":
            await connection.send(
                json.dumps(
                    {
                        "type": "action.request",
                        "id": "action-2",
                        "re": turns[-1],
                        "tool": "desktop.type_submit",
                        "args": {"text": "not sent"},
                        "why": "Send the reply",
                    }
                )
            )
        elif message.type == "action.result" and message.re == "action-2":
            await connection.send(
                json.dumps(
                    {
                        "type": "turn.reply",
                        "re": turns[-1],
                        "text": "Handled.",
                        "stopped": None,
                        "steps": 2,
                        "audio_url": None,
                    }
                )
            )

    async with FakeBiflokServer(script) as server:
        bee = await wire_end_to_end(tmp_path, application, server)
        try:
            bee.overlay.drive_toggle.setChecked(True)
            bee.overlay.submitted.emit("Close the dialog and send the reply")

            await wait_until(lambda: bee.overlay.confirm_card.prompt is not None)
            assert bee.overlay.confirm_card.detail.text() == "→ click (200,200): Close the dialog"
            assert bee.overlay.confirm_card.why.text() == "Biflok asked you to confirm this action"
            bee.overlay.confirm_card.allow_button.click()

            await wait_until(
                lambda: bee.overlay.confirm_card.prompt is not None
                and "type_submit" in bee.overlay.confirm_card.detail.text()
            )
            bee.overlay.confirm_card.deny_button.click()

            await wait_until(lambda: "Handled." in bee.overlay.transcript_view.toPlainText())

            results = server.sent("action.result")
            assert results[0].ok is True
            assert results[1].ok is False
            # 02: the denial travels in `note`, the field the server reads (defect 2).
            assert results[1].note == DECLINED_NOTE
            assert results[1].error is None
            # Only the allowed click reached the screen; the denied typing did not.
            assert len(bee.platform.events_of("button")) == 2
            assert bee.platform.events_of("key") == []
        finally:
            await bee.wiring.controller.close()


async def test_the_real_overlay_asks_the_question_and_answers_it(tmp_path, application):
    """`desktop.ask_user` end to end: the real card, the real client, the answer as the note."""
    turns: list[str] = []

    async def script(connection, message):
        if message.type == "turn.start":
            turns.append(message.id)
            await connection.send(
                json.dumps(
                    {
                        "type": "action.request",
                        "id": "action-ask",
                        "re": message.id,
                        "tool": "desktop.ask_user",
                        "args": {"question": "Which folder should I open?"},
                    }
                )
            )
        elif message.type == "action.result":
            await connection.send(
                json.dumps(
                    {
                        "type": "turn.reply",
                        "re": turns[-1],
                        "text": "Opening Downloads.",
                        "stopped": None,
                        "steps": 1,
                        "audio_url": None,
                    }
                )
            )

    async with FakeBiflokServer(script) as server:
        bee = await wire_end_to_end(tmp_path, application, server)
        try:
            bee.overlay.submitted.emit("Ask me which folder")  # "Let it drive" stays off
            await wait_until(lambda: bee.overlay.ask_card.pending)

            assert bee.overlay.ask_card.question_label.text() == "Which folder should I open?"
            bee.overlay.ask_card.answer_input.setText("Downloads")
            bee.overlay.ask_card.send_button.click()

            await wait_until(
                lambda: "Opening Downloads." in bee.overlay.transcript_view.toPlainText()
            )
            result = server.sent("action.result")[0]
            assert (result.ok, result.note) == (True, "Downloads")  # 02: the answer is the note
            assert bee.overlay.ask_card.isHidden() is True  # and the card goes away
        finally:
            await bee.wiring.controller.close()


async def test_stop_from_the_overlay_cancels_the_turn(tmp_path, application):
    async def script(connection, message):
        if message.type == "turn.start":
            await connection.send(
                json.dumps({"type": "turn.delta", "re": message.id, "text": "Working… "})
            )
        elif message.type == "turn.cancel":
            await connection.send(
                json.dumps(
                    {
                        "type": "turn.reply",
                        "re": message.re,
                        "text": "",
                        "stopped": "cancelled",
                        "steps": 1,
                        "audio_url": None,
                    }
                )
            )

    async with FakeBiflokServer(script) as server:
        bee = await wire_end_to_end(tmp_path, application, server)
        try:
            bee.overlay.drive_toggle.setChecked(True)
            bee.overlay.submitted.emit("do something slow")
            await wait_until(lambda: bee.wiring.controller.busy)
            assert bee.overlay.stop_button.isHidden() is False

            bee.overlay.stop_button.click()
            await wait_until(lambda: not bee.wiring.controller.busy)

            assert STOPPED_TEXT in bee.overlay.transcript_view.toPlainText()
            assert server.sent("turn.cancel")
        finally:
            await bee.wiring.controller.close()


async def test_the_app_builds_a_tray_and_binds_its_signals(tmp_path, application):
    overlay = bee_app.Overlay()
    try:
        wiring = bee_app.build_wiring(
            platform=None, config=Config(), client=None, store=None, overlay=overlay
        )
        tray = wiring.tray
        assert tray is not None
        await wiring.controller.start()  # nothing is configured: the error state is the truth
        assert wiring.controller.state.error == NO_CONNECTION_TEXT
        tray.set_state(wiring.controller.state)
        assert "error" in tray.toolTip()

        # 04 §4.5's menu reaches the controller: Open shows the overlay, Ask… focuses the input.
        overlay.show()
        tray.action("open").trigger()
        assert overlay.isVisible() is True
        overlay.minimize()
        tray.action("ask").trigger()
        assert overlay.isVisible() is True
        assert overlay.focusWidget() is overlay.input  # Ask… puts the cursor in the input box

        # Watch comes from the tray too; the controller switches mode on its own.
        tray.action("watch").trigger()
        await asyncio.sleep(0)
        assert wiring.controller.watching is True

        # Quit goes to the app's own shutdown, not to Qt inside the controller.
        quit_seen: list[bool] = []
        wiring.controller.on_quit = lambda: quit_seen.append(True)
        tray.action("quit").trigger()
        assert quit_seen == [True]
    finally:
        overlay.close()


def test_the_observer_needs_the_platform_the_store_and_a_session(tmp_path):
    store = NotesStore(tmp_path / "notes.db")
    try:
        assert (
            bee_app.create_observer(platform=None, store=store, client=object(), config=Config())
            is None
        )
        assert (
            bee_app.create_observer(platform=None, store=None, client=None, config=Config())
            is None
        )
    finally:
        store.close()


def test_the_observer_is_unavailable_without_its_module(tmp_path, monkeypatch):
    import sys

    platform = FakePlatform()
    store = NotesStore(tmp_path / "notes.db")
    monkeypatch.setitem(sys.modules, "biflok_desktop_bee.observer", None)
    try:
        observer = bee_app.create_observer(
            platform=platform, store=store, client=object(), config=Config()
        )

        assert observer is None  # "observer unavailable", and the app runs on
    finally:
        store.close()


def test_the_observer_is_wired_late_from_db19(tmp_path):
    pytest.importorskip("biflok_desktop_bee.observer")
    platform = FakePlatform()
    store = NotesStore(tmp_path / "notes.db")
    try:
        observer = bee_app.create_observer(
            platform=platform, store=store, client=object(), config=Config()
        )

        assert observer is not None
        assert type(observer).__module__ == "biflok_desktop_bee.observer"
        for hook in ("start", "stop", "pause", "resume", "paused", "observe_now", "note_task_turn"):
            assert hasattr(observer, hook), f"DB-19's observer has no {hook}"
    finally:
        store.close()


def test_a_client_needs_both_a_url_and_a_token(monkeypatch):
    monkeypatch.setattr(bee_app, "get_token", lambda: None)
    assert bee_app.create_client(Config()) is None
    assert bee_app.create_client(Config(biflok_url="https://biflok.example")) is None

    monkeypatch.setattr(bee_app, "get_token", lambda: TOKEN)
    assert bee_app.create_client(Config(biflok_url="")) is None
    client = bee_app.create_client(Config(biflok_url="https://biflok.example"))
    assert isinstance(client, BiflokClient)
    assert client.url == "wss://biflok.example/v1/desktop"


def test_a_plain_ws_url_for_another_host_is_refused(monkeypatch):
    monkeypatch.setattr(bee_app, "get_token", lambda: TOKEN)

    assert bee_app.create_client(Config(biflok_url="ws://flaky.example")) is None


def test_the_overlay_placeholder_name_still_names_the_real_overlay(application):
    window = bee_app.OverlayPlaceholder()
    try:
        assert window.windowTitle() == "Desktop Bee — overlay"
        assert isinstance(window, bee_app.Overlay)
    finally:
        window.close()


def test_clear_forgets_the_history_and_empties_the_overlay():
    controller, view = make_idle_controller()
    controller._history.append(protocol.HistoryEntry(role="user", text="hi"))
    assert controller.clear_chat() is True
    assert controller._history == []
    assert view.cleared == 1


def test_clear_is_refused_while_a_turn_runs():
    controller, view = make_idle_controller()
    controller._busy = True
    controller._history.append(protocol.HistoryEntry(role="user", text="hi"))
    assert controller.clear_chat() is False
    assert len(controller._history) == 1
    assert getattr(view, "cleared", 0) == 0


def make_idle_controller():
    view = RecordingView()
    return SessionController(platform=FakePlatform(), view=view, store=None), view


async def test_a_drive_turn_hands_the_keyboard_back_when_the_overlay_has_it(monkeypatch):
    from biflok_desktop_bee import controller as controller_module
    from biflok_desktop_bee.platform.base import WindowInfo

    monkeypatch.setattr(controller_module, "REFOCUS_SETTLE_SECONDS", 0)
    calls = []

    class Platform(FakePlatform):
        window = WindowInfo(app="org.biflok.desktopbee", title="Desktop Bee — overlay")

        def active_window(self):
            return self.window

        def refocus_target(self):
            calls.append(True)
            return True

    controller = SessionController(platform=Platform(), view=RecordingView(), store=None)
    controller._allow_actions = True
    await controller._hand_back_keyboard()
    assert calls == [True]

    Platform.window = WindowInfo(app="org.kde.kate", title="notes")
    await controller._hand_back_keyboard()
    controller._allow_actions = False
    Platform.window = WindowInfo(app="org.biflok.desktopbee", title="Desktop Bee — overlay")
    await controller._hand_back_keyboard()
    assert calls == [True]


# -- desktop.open --------------------------------------------------------------------------


async def test_open_starts_the_program_and_answers_with_a_note(tmp_path, monkeypatch):
    from biflok_desktop_bee import controller as controller_module

    opened: list[object] = []

    def fake_open(target: object) -> str:
        opened.append(target)
        return "started Firefox Web Browser"

    monkeypatch.setattr(controller_module, "launch", fake_open)
    script = answer("desktop.open", {"target": "firefox"}, why="Start the browser")
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Open Firefox")

    result = script.results[0]
    assert opened == ["firefox"]
    assert result.ok is True
    assert result.note == "started Firefox Web Browser"
    assert bee.clock.now >= controller_module.OPEN_SETTLE_SECONDS


async def test_open_reports_a_program_it_cannot_find(tmp_path, monkeypatch):
    from biflok_desktop_bee import controller as controller_module
    from biflok_desktop_bee.launcher import LaunchError

    def missing(_target: object) -> str:
        raise LaunchError("no installed program matches that name")

    monkeypatch.setattr(controller_module, "launch", missing)
    script = answer("desktop.open", {"target": "photoshop"})
    bee = await build(tmp_path, script=script)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Open Photoshop")

    assert script.results[0].ok is False
    assert script.results[0].error == "no installed program matches that name"


async def test_open_needs_let_it_drive(tmp_path, monkeypatch):
    from biflok_desktop_bee import controller as controller_module

    opened: list[object] = []
    monkeypatch.setattr(controller_module, "launch", lambda target: opened.append(target))
    script = answer("desktop.open", {"target": "firefox"})
    bee = await build(tmp_path, script=script)

    await bee.controller.ask("Open Firefox")

    assert script.results[0].ok is False
    assert script.results[0].error == REASON_ACTIONS_OFF
    assert opened == []


async def test_open_raises_the_window_and_says_it_is_in_front(tmp_path, monkeypatch):
    from biflok_desktop_bee import controller as controller_module
    from biflok_desktop_bee.launcher import Opened

    monkeypatch.setattr(
        controller_module,
        "launch",
        lambda target: Opened("started LibreWolf", "LibreWolf", ("librewolf",)),
    )
    script = answer("desktop.open", {"target": "browser"})
    bee = await build(tmp_path, script=script)
    raised: list[tuple[str, ...]] = []

    def bring_forward(names):
        raised.append(tuple(names))
        bee.platform.set_active_window(WindowInfo(app="librewolf", title="New Tab"))
        return True

    bee.platform.bring_forward = bring_forward
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Open a browser")

    assert raised == [("librewolf",)]
    assert script.results[0].note == "started LibreWolf; its window is now in front"


@pytest.mark.parametrize("still_there", [True, False])
async def test_opening_a_program_twice_in_a_turn_raises_its_window(tmp_path, monkeypatch, still_there):
    from biflok_desktop_bee import controller as controller_module
    from biflok_desktop_bee.launcher import Opened

    started: list[str] = []

    def launch(target):
        started.append(target)
        bee.platform.set_active_window(WindowInfo(app="dolphin", title="Home"))
        return Opened("started Dolphin", "Dolphin", ("dolphin",))

    monkeypatch.setattr(controller_module, "launch", launch)
    notes: list[str] = []

    async def script(client, turn, cancel):
        notes.append((await turn["on_action"](action("desktop.open", {"target": "dolphin"}))).note)
        bee.platform.set_active_window(WindowInfo(app="claude", title="Chat"))
        notes.append((await turn["on_action"](action("desktop.open", {"target": "Dolphin "}))).note)
        return TurnResult(turn_id="turn-1", text="Done.")

    def bring_forward(names):
        if still_there:
            bee.platform.set_active_window(WindowInfo(app="dolphin", title="Home"))
        return True

    bee = await build(tmp_path, script=script)
    bee.platform.bring_forward = bring_forward
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Open Dolphin")
    assert len(started) == (1 if still_there else 2)  # a window closed meanwhile: start it again
    assert ("open already" in notes[1]) is still_there

    started.clear()
    await bee.controller.ask("Open Dolphin")  # the next task starts its own
    assert started[0] == "dolphin"


async def test_open_says_where_the_window_is(tmp_path, monkeypatch):
    from biflok_desktop_bee import controller as controller_module
    from biflok_desktop_bee.launcher import Opened

    monkeypatch.setattr(controller_module, "launch",
                        lambda target: Opened("started Dolphin", "Dolphin", ("dolphin",)))
    script = answer("desktop.open", {"target": "dolphin"})
    bee = await build(tmp_path, script=script)
    bee.platform.set_active_window(WindowInfo(app="dolphin", title="Home"))
    bee.platform.bring_forward = lambda names: True
    bee.platform.active_area = lambda: Rect(128.0, 72.0, 256.0, 360.0)
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Open Dolphin")

    note = script.results[0].note
    assert "between x 100 and 300 and y 100 and 600" in note
    area = script.results[0].active_window.area
    assert (area.x, area.y, area.w, area.h) == (128, 72, 256, 360)


async def test_open_says_so_when_the_window_stays_hidden(tmp_path, monkeypatch):
    from biflok_desktop_bee import controller as controller_module
    from biflok_desktop_bee.launcher import Opened

    monkeypatch.setattr(
        controller_module,
        "launch",
        lambda target: Opened("started LibreWolf", "LibreWolf", ("librewolf",)),
    )
    script = answer("desktop.open", {"target": "browser"})
    bee = await build(tmp_path, script=script)
    bee.platform.set_active_window(WindowInfo(app="wave", title="terminal"))
    calls: list[int] = []
    bee.platform.bring_forward = lambda names: calls.append(1) or True
    bee.controller.set_allow_actions(True)

    await bee.controller.ask("Open a browser")

    note = script.results[0].note
    assert len(calls) == controller_module.OPEN_FORWARD_TRIES
    assert "not in front" in note and "wave" in note
