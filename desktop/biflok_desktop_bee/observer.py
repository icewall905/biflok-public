"""The observer: when a changed screen is worth a note, and keeping the notes current (05 §5.2).

The observer is the only component that decides *by itself* to spend a model call, so every
decision it makes is one of the plan's:

* it runs only while the user is watching — `start()` begins the decision loop and `stop()` ends
  it — and `pause()` / `resume()` (the tray's and the notes window's "Pause notes" 05 §5.4)
  suspend it, for 15 minutes, an hour, or until resumed;
* it never looks while the focused window is private (06 §6.3) or the screen is locked;
* it asks Biflok for a note only when the frame moved (`CHANGE_HAMMING` or more of dHash Hamming
  distance), the focused app changed, or `HEARTBEAT_SECONDS` passed on a screen that did not move
  at all — and never more often than `observe_min_seconds` (05 §5.2: one per 20 s by default,
  which is also the protocol's three observations per minute);
* a screen that has not moved for `IDLE_SECONDS` gets exactly one local `idle` note and no
  further looks until it moves again;
* the answer becomes a note in the local store (`source='observer'`) unless it says the same
  thing as the previous one (`DUPLICATE_RATIO`), and a session that reaches 20 unfolded notes is
  compacted into its summary with one `summarize` request (05 §5.2);
* a finished driving turn leaves one `source='task'` note, "Did: <request> -> <first line>".

Constructor — the dependency injection the session controller (DB-20) uses
----------------------------------------------------------------------------
::

    Observer(store, client, capture, *,
             active_window, config,
             clock=time.monotonic, sleep=asyncio.sleep,
             screen_lock=None)

`store`
    A `notes.NotesStore`: the only place a note ever goes. Starting and ending sessions is the
    controller's job, so the observer writes into whichever session is open and skips when there
    is none.
`client`
    Anything with `BiflokClient`'s two request methods — ``observe(frame=..., previous=...,
    active_window=..., recent_notes=..., summary=...)`` and ``summarize(notes=..., summary=...)``.
    The real `client.BiflokClient` satisfies it; tests pass a scripted fake.
`capture`
    Anything with ``latest_frame() -> Frame | None``: `capture.Capture`, or a `Platform` (both
    have it). The observer polls it once per ``poll_seconds``; it never subscribes, so no task is
    created per frame and a frame that arrives while a request is in flight is simply the next
    one it looks at. Handing back the same frame while the screen is static is fine: every
    decision is taken from the dHash and the clock.
`active_window`
    ``() -> WindowInfo | None``, the focused window (`platform.active_window`). It is asked for
    every new frame, and a private window makes the observer skip (06 §6.3).
`config`
    The `config.Config`: `observe_interval_seconds` is the gap between observations (10–300 s in
    the config file, 20 by default) and `privacy_window_classes` / `privacy_title_patterns` are
    06 §6.3's blocklist, compiled once here. The gap is also readable and writable afterwards as
    `observer.observe_min_seconds`, so the controller can adopt the server's
    `welcome.settings.observe_min_seconds` without rebuilding the observer.
`clock`
    ``() -> float``, monotonic seconds. Every deadline in this module is measured on it.
`sleep`
    ``async (seconds) -> None``, how the loop waits between looks. Tests inject a sleep that
    follows a virtual clock, so no test waits for real time.
`screen_lock`
    ``() -> bool | None``: whether the screen is locked; the default None means never. KDE signals
    `org.freedesktop.ScreenSaver.ActiveChanged` on D-Bus, outside this module: DB-20 holds that
    subscription and passes its current state here, so nothing in here needs a bus (and no test
    needs one). A source that raises counts as locked rather than as unlocked. A controller that
    can only wire the watcher after construction assigns `observer.screen_lock` instead.

What is never logged (06 §6.5)
------------------------------
The observer logs decisions, never content. No frame bytes and no note text reach a `log` call at
any level, and no exception is logged with its message or a traceback: only the error's type,
counts, activity names and minutes.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import difflib
import logging
import math
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol

from .config import Config
from .notes import (
    SOURCE_OBSERVER,
    SOURCE_TASK,
    Note,
    NotesError,
    NotesStore,
    Session,
    text_for_model,
)
from .platform.base import Frame, WindowInfo
from .protocol import NoteEntry, ObservationNote, ObserveResult, SummarizeResult
from .safety import PrivacyBlocklist

log = logging.getLogger(__name__)

# -- 05 §5.2's numbers ------------------------------------------------------------------------

#: Below this dHash Hamming distance nothing on screen moved enough to be worth a note.
CHANGE_HAMMING = 6

#: The previous frame rides along only while the change is smaller than this (05 §5.2).
PREVIOUS_HAMMING = 20

#: A screen that does not move still gets one observation every five minutes (05 §5.2).
HEARTBEAT_SECONDS = 300.0

#: No material change for ten minutes means the user is away from the screen (05 §5.2).
IDLE_SECONDS = 600.0

#: `recent_notes[-5:]` (05 §5.2).
RECENT_NOTES = 5

#: A note at least this similar to the previous one is a duplicate (05 §5.2).
DUPLICATE_RATIO = 0.9

#: How often the loop looks at `latest_frame()`. Capture runs at 1 fps, so a quarter of a second
#: keeps the reaction time well inside one frame without waking up more than four times a second.
POLL_SECONDS = 0.25

#: The one note an idle spell writes, and the activity it is filed under (05 §5.2).
IDLE_NOTE_TEXT = "idle"
IDLE_ACTIVITY = "idle"

#: "Did: <user request> -> <reply first line>", and what stands in for a reply with no text.
TASK_NOTE_PREFIX = "Did: "
TASK_NOTE_SEPARATOR = " -> "
NO_REPLY_TEXT = "(no reply)"

#: The task note's cap: a model's first line can be long, and a note is read in a list.
TASK_NOTE_MAX_CHARS = 500

#: `pause(minutes=None)` means "until `resume()`": a deadline that never arrives.
PAUSED_UNTIL_RESUMED = math.inf


# -- Small helpers -----------------------------------------------------------------------------


def hamming(left: int, right: int) -> int:
    """How many bits two dHashes differ in.

    This is `capture.hamming`, repeated here because importing `capture` pulls in GStreamer and
    `gi.require_version("Gst", ...)` at import time; the observer itself needs no GStreamer.
    """
    return int(left ^ right).bit_count()


def _save_debug(frame: Frame, kind: str) -> None:
    """Settings › "Save debug frames": keep the frame the observer sends, and log its age."""
    from .controller import save_debug_frame  # here: the controller imports this module

    try:
        path = save_debug_frame(frame, kind)
    except OSError as error:
        log.warning("a debug frame could not be saved (%s)", type(error).__name__)
        return
    age = time.monotonic() - float(getattr(frame, "timestamp", 0.0) or 0.0)
    log.info("debug: frame out (%s), captured %.2f s ago, dhash %s, saved %s",
             kind, age, getattr(frame, "dhash", "?"), path.name)


def frame_data_url(frame: Frame) -> str:
    """One frame as the `data:` URL `observe` carries (02 "Limits"). Never logged."""
    return "data:image/jpeg;base64," + base64.b64encode(frame.jpeg).decode("ascii")


def one_line(text: object) -> str:
    """`text` with every run of whitespace collapsed to a single space."""
    return " ".join(str(text if text is not None else "").split())


def first_line(text: object) -> str:
    """The first non-empty line of `text`, whitespace collapsed, or "" when there is none."""
    for line in str(text if text is not None else "").splitlines():
        cleaned = one_line(line)
        if cleaned:
            return cleaned
    return ""


def task_note_text(request: object, reply: object) -> str:
    """The one task note a finished driving turn leaves: "Did: <request> -> <first line>"."""
    asked = one_line(request)
    answered = first_line(reply) or NO_REPLY_TEXT
    text = f"{TASK_NOTE_PREFIX}{asked}{TASK_NOTE_SEPARATOR}{answered}"
    if len(text) > TASK_NOTE_MAX_CHARS:
        text = text[: TASK_NOTE_MAX_CHARS - 1].rstrip() + "…"
    return text


def similarity(left: str, right: str) -> float:
    """`difflib`'s similarity ratio between two note texts (05 §5.2's duplicate guard)."""
    return difflib.SequenceMatcher(None, left or "", right or "").ratio()


# -- The seams ---------------------------------------------------------------------------------


class FrameSource(Protocol):
    """What the observer needs from capture: the newest frame, or None while it is stopped."""

    def latest_frame(self) -> Frame | None:
        """The newest frame, or None before `start` and after `stop`."""
        ...


class ObserverClient(Protocol):
    """The two Biflok requests the observer makes (`client.BiflokClient` satisfies this)."""

    async def observe(
        self,
        frame: str,
        previous: str | None = None,
        active_window: WindowInfo | None = None,
        recent_notes: Sequence[str] | None = None,
        summary: str = "",
    ) -> ObserveResult:
        """Ask for a note about this frame (02 `observe`)."""
        ...

    async def summarize(
        self,
        notes: Sequence[NoteEntry] | None = None,
        summary: str = "",
    ) -> SummarizeResult:
        """Fold these notes into a session summary (02 `summarize`)."""
        ...


# -- The observer ------------------------------------------------------------------------------


class Observer:
    """Decides when the screen changed enough to ask Biflok for a note (05 §5.2, DB-19).

    Construct it with the injection documented in the module docstring, `start()` it while the
    user is watching, and feed nothing else: it reads the newest frame from `capture` and the
    focused window from `active_window` itself. `pause()` / `resume()` are what Driving and the
    user's "Pause notes" use, and `note_task_turn()` writes the one task note a driving turn
    leaves behind.
    """

    def __init__(
        self,
        store: NotesStore,
        client: ObserverClient,
        capture: FrameSource,
        *,
        active_window: Callable[[], WindowInfo | None],
        config: Config,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        screen_lock: Callable[[], bool] | None = None,
    ) -> None:
        self._store = store
        self._client = client
        self._capture = capture
        self._active_window = active_window
        self._clock = clock
        self._sleep = sleep
        self._screen_lock = screen_lock
        # 06 §6.3's defaults plus the user's own list, compiled once: a pattern that does not
        # compile fails here, at construction, not while a private window is on screen.
        self._blocklist = PrivacyBlocklist.from_config(config)
        self.observe_min_seconds = config.observe_interval_seconds
        #: Settings › "Save debug frames" (app.py keeps it current).
        self.debug_frames = bool(getattr(config, "debug_save_frames", False))
        self.poll_seconds = POLL_SECONDS

        # Lifecycle: the loop, and one request at a time (observe and summarize share it).
        self._task: asyncio.Task[None] | None = None
        self._started = False
        self._request_lock = asyncio.Lock()

        # Pause: a monotonic deadline, or PAUSED_UNTIL_RESUMED while `resume()` has not come.
        self._paused_until: float | None = None

        # Cadence: what was last sent, when, and with which app in focus.
        self._last_sent: Frame | None = None
        self._last_sent_at: float | None = None
        self._last_app: str | None = None
        self._sent = 0

        # Idle: the dHash the screen settled on, since when, and whether the note is written.
        self._stable_dhash: int | None = None
        self._stable_since: float | None = None
        self._idle_noted = False

        # Set when a tick was skipped for a reason that makes the idle timer meaningless.
        self._reanchor = False

    # -- Lifecycle ---------------------------------------------------------------------------

    async def start(self) -> None:
        """Begin watching: the decision loop runs until `stop()` (05 §5.2)."""
        if self._task is not None:
            return
        self._reset()
        self._started = True
        self._task = asyncio.create_task(self._run(), name="desktop-bee-observer")
        log.debug(
            "observer started (a look every %gs, at most one observation per %gs)",
            self.poll_seconds,
            self.observe_min_seconds,
        )

    async def stop(self) -> None:
        """End watching: no further looks, and the cadence starts from scratch next time."""
        self._started = False
        task, self._task = self._task, None
        self._reset()
        if task is None:
            return
        task.cancel()
        # The loop may be waiting on a request; cancelling it is the whole point, so the
        # CancelledError it raises is expected and swallowed here.
        with contextlib.suppress(asyncio.CancelledError):
            await task
        log.debug("observer stopped")

    def _reset(self) -> None:
        """Forget the cadence of the last watch: a new session's first frame is observed."""
        self._last_sent = None
        self._last_sent_at = None
        self._last_app = None
        self._sent = 0
        self._stable_dhash = None
        self._stable_since = None
        self._idle_noted = False
        self._reanchor = False

    @property
    def started(self) -> bool:
        """Whether the decision loop is running (the user is watching)."""
        return self._started and self._task is not None and not self._task.done()

    # -- Pause, resume and the screen lock ---------------------------------------------------

    @property
    def paused(self) -> bool:
        """Whether observing is paused right now; a timed pause ends by itself (05 §5.4)."""
        return self._paused_until is not None and self._clock() < self._paused_until

    def pause(self, minutes: float | None = None) -> None:
        """Stop observing for `minutes`, or until `resume()` when `minutes` is None (05 §5.4)."""
        if minutes is None:
            self._paused_until = PAUSED_UNTIL_RESUMED
        else:
            span = float(minutes)
            if not math.isfinite(span) or span <= 0:
                raise ValueError(f"a pause lasts a positive number of minutes, not {minutes!r}")
            self._paused_until = self._clock() + span * 60.0
        self._reanchor = True
        log.debug(
            "observer paused (%s)",
            "until resumed" if minutes is None else f"for {minutes:g} minutes",
        )

    def resume(self) -> None:
        """Undo `pause()`; the idle timer starts again from the next frame."""
        if self._paused_until is not None:
            log.debug("observer resumed")
        self._paused_until = None
        self._reanchor = True

    @property
    def locked(self) -> bool:
        """Whether the screen is locked, asked of the injected source (05 §5.2).

        The controller feeds `ActionContext.screen_locked` from here too: a locked screen refuses
        actions as well as observations (06 §6.1, 06 §6.2). A source that fails counts as locked.
        """
        source = self._screen_lock
        if source is None:
            return False
        try:
            return bool(source())
        except Exception as error:  # noqa: BLE001 - any failure means "we cannot tell"
            log.debug(
                "observer: the screen-lock source failed (%s); treating the screen as locked",
                type(error).__name__,
            )
            return True

    @property
    def screen_lock(self) -> Callable[[], bool] | None:
        """The source `locked` asks; assign one to wire a lock watcher after construction."""
        return self._screen_lock

    @screen_lock.setter
    def screen_lock(self, source: Callable[[], bool] | None) -> None:
        self._screen_lock = source

    # -- One observation on demand -----------------------------------------------------------

    async def observe_now(self) -> Note | None:
        """Observe the newest frame now, ignoring the gap and the change test (05 §5.2).

        The paused, locked and private-window rules still apply: "look now" is not a way around
        06 §6.3. Returns the note that was stored, or None when nothing was asked or stored.
        """
        frame = self._latest_frame()
        if frame is None:
            return None
        try:
            window = self._active_window()
        except Exception as error:  # noqa: BLE001 - without the window we cannot rule out a private one
            log.debug(
                "observer: no observation now; the active window is unknown (%s)",
                type(error).__name__,
            )
            return None
        return await self._consider(frame, window, self._clock(), force=True)

    # -- The task note a driving turn leaves -------------------------------------------------

    def note_task_turn(self, request: str, reply: str) -> Note | None:
        """Store one `source='task'` note for a finished driving turn (05 §5.2).

        The note says what was asked and how the reply began, so the user can find the turn again
        in the notes window and delete it if they would rather not keep it. It is written once per
        turn, so the duplicate guard (which exists for model-written observations) does not apply.
        """
        session = self._store.current_session()
        if session is None:
            log.debug("observer: no session is open, so the task note was not stored")
            return None
        text = task_note_text(request, reply)
        try:
            note = self._store.add_note(
                text,
                session_id=session.id,
                app=self._current_app(),
                source=SOURCE_TASK,
                importance=1,
            )
        except (NotesError, ValueError) as error:
            log.warning("observer: the task note could not be stored (%s)", type(error).__name__)
            return None
        log.debug("observer: stored the task note of a turn")
        return note

    # -- The loop ----------------------------------------------------------------------------

    async def _run(self) -> None:
        """Look at the frame source once per `poll_seconds` while watching."""
        while self._started:
            await self._sleep(self.poll_seconds)
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a bad tick must never end the observer
                log.warning("observer: a tick failed (%s)", type(error).__name__)

    async def _tick(self) -> None:
        """One pass of 05 §5.2's decision list, in the plan's order.

        Every tick looks at the newest frame the source has, which may still be the previous one
        while the screen is static (capture makes a new frame a second, a platform that paints on
        demand hands back the same object). That is deliberate: every decision below is taken
        from the frame's dHash and the clock, so one frame seen four times decides nothing twice,
        while the heartbeat and the idle timer keep running on a screen that never changes.
        """
        if not self._started:
            return
        if self.paused or self.locked:
            self._reanchor = True
            return
        frame = self._latest_frame()
        if frame is None:
            return
        try:
            window = self._active_window()
        except Exception as error:  # noqa: BLE001 - without the window we cannot rule out a private one
            log.debug(
                "observer: skipped a frame; the active window is unknown (%s)",
                type(error).__name__,
            )
            self._reanchor = True
            return
        if self._blocklist.matches(window):
            # 06 §6.3: a private window means the observer does not look at all.
            self._reanchor = True
            return
        if self._reanchor:
            self._reanchor = False
            self._stable_dhash = None
            self._stable_since = None
        now = self._clock()
        if await self._settle_idle(frame, window, now):
            return
        await self._consider(frame, window, now, force=False)

    # -- Idle --------------------------------------------------------------------------------

    async def _settle_idle(self, frame: Frame, window: WindowInfo | None, now: float) -> bool:
        """Track the screen settling; True when this frame must not be observed (05 §5.2).

        "Idle" here means the screen stopped changing: the plan's input signal is the frame's
        dHash, because the observer cannot see the user's input devices. The first frame after a
        change (or after a pause, a lock or a private window) re-anchors the timer, so a spell of
        not looking never turns into an instant idle note.
        """
        if (
            self._stable_since is None
            or self._stable_dhash is None
            or hamming(frame.dhash, self._stable_dhash) >= CHANGE_HAMMING
        ):
            self._stable_dhash = frame.dhash
            self._stable_since = now
            self._idle_noted = False
            return False
        if self._idle_noted:
            return True
        if now - self._stable_since < IDLE_SECONDS:
            return False
        self._idle_noted = True
        if self._write_idle_note(window) is not None:
            await self._compact()
        return True

    def _write_idle_note(self, window: WindowInfo | None) -> Note | None:
        """Store the one note an idle spell writes; not model-written, so not duplicate-guarded."""
        session = self._store.current_session()
        if session is None:
            log.debug("observer: the screen is idle, but no session is open to note it in")
            return None
        try:
            note = self._store.add_note(
                IDLE_NOTE_TEXT,
                session_id=session.id,
                app=None if window is None else window.app,
                activity=IDLE_ACTIVITY,
                source=SOURCE_OBSERVER,
                importance=1,
            )
        except (NotesError, ValueError) as error:
            log.warning("observer: the idle note could not be stored (%s)", type(error).__name__)
            return None
        log.info("observer: no change for %g minutes, noted as idle", IDLE_SECONDS / 60)
        return note

    # -- One observation ---------------------------------------------------------------------

    async def _consider(
        self,
        frame: Frame,
        window: WindowInfo | None,
        now: float,
        *,
        force: bool,
    ) -> Note | None:
        """Apply the cadence rules to this frame and, if they allow it, ask for a note."""
        async with self._request_lock:
            # A pause or a lock may have arrived while the previous request was in flight, and
            # `observe_now()` reaches this point with the same rules to honour (06 §6.3).
            if self.paused or self.locked:
                return None
            if self._blocklist.matches(window):
                return None
            distance = (
                None if self._last_sent is None else hamming(frame.dhash, self._last_sent.dhash)
            )
            app = None if window is None else window.app
            app_changed = app != self._last_app
            if not force:
                if self._last_sent_at is not None:
                    if now - self._last_sent_at < self.observe_min_seconds:
                        return None
                if not self._worth_sending(distance, app_changed, now):
                    return None
            session = self._store.current_session()
            if session is None:
                log.debug("observer: no session is open, so nothing was observed")
                return None
            previous = (
                frame_data_url(self._last_sent)
                if distance is not None and distance < PREVIOUS_HAMMING
                else None
            )
            data_url = frame_data_url(frame)
            if self.debug_frames:
                _save_debug(frame, "observe")
            recent = self._recent_notes(session)
            # The attempt counts, not the answer: a server that is failing must not be asked
            # again on the next tick, only after the gap has passed.
            self._last_sent = frame
            self._last_sent_at = now
            self._last_app = app
            self._sent += 1
            try:
                result = await self._client.observe(
                    frame=data_url,
                    previous=previous,
                    active_window=window,
                    recent_notes=recent,
                    summary=session.summary,
                )
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - the loop must survive a failed request
                log.warning("observer: the observation failed (%s)", type(error).__name__)
                return None
            note = self._store_observation(session.id, result, app)
            if note is not None:
                await self._compact()
            return note

    def _worth_sending(self, distance: int | None, app_changed: bool, now: float) -> bool:
        """05 §5.2's rule: nothing moved and the app is the same, unless the heartbeat is due."""
        if distance is not None and distance < CHANGE_HAMMING and not app_changed:
            if self._last_sent_at is None:
                return True
            return now - self._last_sent_at >= HEARTBEAT_SECONDS
        return True

    def _recent_notes(self, session: Session) -> list[str]:
        """The last five notes of the session, oldest first (05 §5.2)."""
        recent = self._store.notes(session.id, newest_first=True, limit=RECENT_NOTES)
        return [note.text for note in reversed(recent)]

    # -- Storing what came back --------------------------------------------------------------

    def _store_observation(
        self, session_id: str, result: ObserveResult, app: str | None
    ) -> Note | None:
        """Store one `observe.result`'s note unless it repeats the previous one (05 §5.2)."""
        observed: ObservationNote | None = result.note
        if observed is None:
            log.debug("observer: no note (%s)", result.skip_reason or "no reason given")
            return None
        if self._is_duplicate(session_id, observed.text):
            log.debug("observer: dropped a note that repeats the previous one")
            return None
        try:
            note = self._store.add_note(
                observed.text,
                session_id=session_id,
                app=observed.app or app,
                activity=observed.activity,
                importance=observed.importance,
                tags=observed.tags,
                source=SOURCE_OBSERVER,
            )
        except (NotesError, ValueError) as error:
            log.warning("observer: the note could not be stored (%s)", type(error).__name__)
            return None
        log.debug("observer: stored one note (%s)", observed.activity)
        return note

    def _is_duplicate(self, session_id: str, text: str) -> bool:
        """Whether `text` is at least `DUPLICATE_RATIO` similar to the previous note (05 §5.2).

        "The previous one" is the newest note of the session, whichever source wrote it, so a note
        the user wrote from the notes window counts as previous too.
        """
        previous = self._store.notes(session_id, newest_first=True, limit=1)
        if not previous:
            return False
        return similarity(previous[0].text, text) >= DUPLICATE_RATIO

    # -- Compaction --------------------------------------------------------------------------

    async def _compact(self) -> None:
        """Fold 20 or more unfolded notes into the session summary (05 §5.2).

        The notes stay visible and searchable; only what goes into the next request's context
        changes. An empty answer is not stored: folding the notes without a summary would drop
        them from the context for nothing.
        """
        session = self._store.current_session()
        if session is None or not self._store.needs_compaction(session.id):
            return
        unfolded = self._store.unfolded_notes(session.id)
        if not unfolded:
            return
        try:
            result = await self._client.summarize(
                notes=[NoteEntry(at=note.at, text=text_for_model(note), app=note.app)
                       for note in unfolded],
                summary=session.summary,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - compaction is retried with the next note
            log.warning("observer: the compaction failed (%s)", type(error).__name__)
            return
        summary = (result.summary or "").strip()
        if not summary:
            log.warning("observer: the compaction returned no summary; the notes stay unfolded")
            return
        try:
            folded = self._store.record_compaction(session.id, summary)
        except NotesError as error:
            log.warning("observer: the summary could not be stored (%s)", type(error).__name__)
            return
        log.info("observer: folded %s notes into the session summary", folded)

    # -- The frame source and the focused window ---------------------------------------------

    def _latest_frame(self) -> Frame | None:
        try:
            return self._capture.latest_frame()
        except Exception as error:  # noqa: BLE001 - a source that fails is a frame we do not have
            log.debug("observer: the frame source failed (%s)", type(error).__name__)
            return None

    def _current_app(self) -> str | None:
        """The focused app's name, for a note written outside the loop; never its title."""
        try:
            window = self._active_window()
        except Exception:  # noqa: BLE001 - the app name is a nicety, not a reason to fail
            return None
        return None if window is None else window.app

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        state = "paused" if self.paused else ("watching" if self.started else "idle")
        return f"Observer({state}, observations={self._sent})"


__all__ = [
    "CHANGE_HAMMING",
    "DUPLICATE_RATIO",
    "HEARTBEAT_SECONDS",
    "IDLE_ACTIVITY",
    "IDLE_NOTE_TEXT",
    "IDLE_SECONDS",
    "NO_REPLY_TEXT",
    "Observer",
    "PAUSED_UNTIL_RESUMED",
    "POLL_SECONDS",
    "PREVIOUS_HAMMING",
    "RECENT_NOTES",
    "TASK_NOTE_MAX_CHARS",
    "TASK_NOTE_PREFIX",
    "TASK_NOTE_SEPARATOR",
    "FrameSource",
    "ObserverClient",
    "first_line",
    "frame_data_url",
    "hamming",
    "one_line",
    "similarity",
    "task_note_text",
]
