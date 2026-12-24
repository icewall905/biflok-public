"""The observer (05 §5.2): cadence, heartbeat, duplicate guard, compaction, idle, lock, privacy.

Every test runs on synthetic frames and a virtual clock: `VirtualClock.sleep` parks the observer's
loop until `advance` moves time past its deadline, so one `advance` is exactly one look at the
frame and nothing in this file waits for real time. The client is a scripted fake, the frame
source is an attribute the test writes, the focused window is a value the test sets, and the
screen lock is a boolean the test flips — no D-Bus, no portal, no capture pipeline.

The frames' JPEG bytes are real 1280×720 JPEGs, so the `data:` URLs the observer sends are the
ones the protocol validates, but the dHash is chosen by the test: "the screen moved by exactly six
bits" is then an exact statement instead of a guess.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import inspect
import io
import logging
import re
import time
from collections.abc import Callable
from typing import Any

import pytest
from PIL import Image

from biflok_desktop_bee import protocol
from biflok_desktop_bee.client import NotConnectedError
from biflok_desktop_bee.config import Config
from biflok_desktop_bee.notes import NotesStore
from biflok_desktop_bee.observer import (
    CHANGE_HAMMING,
    DUPLICATE_RATIO,
    HEARTBEAT_SECONDS,
    IDLE_ACTIVITY,
    IDLE_NOTE_TEXT,
    IDLE_SECONDS,
    PREVIOUS_HAMMING,
    RECENT_NOTES,
    TASK_NOTE_MAX_CHARS,
    Observer,
    first_line,
    frame_data_url,
    hamming,
    similarity,
    task_note_text,
)
from biflok_desktop_bee.platform.base import FRAME_HEIGHT, FRAME_WIDTH, Frame, FrameMeta, WindowInfo
from biflok_desktop_bee.platform.fake import FakePlatform
from biflok_desktop_bee.protocol import ObservationNote, ObserveResult, SummarizeResult

META = FrameMeta(screen_width=1920, screen_height=1080)

WRITING_WINDOW = WindowInfo(app="kate", title="notes.txt — Kate")
PRIVATE_WINDOW = WindowInfo(app="org.keepassxc.KeePassXC", title="KeePassXC")
INCOGNITO_WINDOW = WindowInfo(app="firefox", title="Private Browsing — Mozilla Firefox")

#: A run of base64-looking characters: what an encoded frame would look like in a log line.
BASE64_PAYLOAD = re.compile(r"[A-Za-z0-9+/]{24,}={0,2}")


# -- Synthetic frames -------------------------------------------------------------------------


@functools.lru_cache(maxsize=8)
def jpeg(*, shade: int = 0) -> bytes:
    """One real 1280×720 JPEG, cached, so the protocol accepts the data URL built from it."""
    image = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (shade, shade, shade))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=70)
    return buffer.getvalue()


def frame(*, bits: int = 0, shade: int = 0, timestamp: float = 0.0) -> Frame:
    """A synthetic frame whose dHash is `bits`: two frames differ by `popcount(a ^ b)` bits."""
    return Frame(jpeg=jpeg(shade=shade), dhash=bits, timestamp=timestamp, meta=META)


def changed(bits: int, *, shade: int = 1) -> Frame:
    """A frame exactly `bits` away from `frame()`: the low `bits` bits of the dHash are flipped."""
    return frame(bits=(1 << bits) - 1, shade=shade)


def moved(*, shade: int = 1) -> Frame:
    """A real change (six bits, 05 §5.2's threshold, written out so the tests pin the number)."""
    return changed(6, shade=shade)


class FakeCapture:
    """The slice of `Capture` the observer uses: the newest frame, and nothing else."""

    def __init__(self) -> None:
        self.frame: Frame | None = None

    def latest_frame(self) -> Frame | None:
        """The frame the test last pushed, or None while capture is stopped."""
        return self.frame


class FakeClient:
    """A stand-in for `BiflokClient`: records the two requests and answers from the test's script."""

    def __init__(self) -> None:
        self.observes: list[dict[str, Any]] = []
        self.summarizes: list[dict[str, Any]] = []
        self.note: ObservationNote | None = None
        self.skip_reason: str | None = "unchanged"
        self.summary_reply = "The user wrote notes in Kate."
        self.observe_error: BaseException | None = None
        self.summarize_error: BaseException | None = None

    async def observe(
        self,
        frame: str,
        previous: str | None = None,
        active_window: WindowInfo | None = None,
        recent_notes: list[str] | None = None,
        summary: str = "",
    ) -> ObserveResult:
        self.observes.append(
            {
                "frame": frame,
                "previous": previous,
                "active_window": active_window,
                "recent_notes": list(recent_notes or ()),
                "summary": summary,
            }
        )
        if self.observe_error is not None:
            raise self.observe_error
        return ObserveResult(
            re=f"observe-{len(self.observes)}", note=self.note, skip_reason=self.skip_reason
        )

    async def summarize(
        self, notes: list[protocol.NoteEntry] | None = None, summary: str = ""
    ) -> SummarizeResult:
        self.summarizes.append({"notes": list(notes or ()), "summary": summary})
        if self.summarize_error is not None:
            raise self.summarize_error
        return SummarizeResult(re=f"summarize-{len(self.summarizes)}", summary=self.summary_reply)


class VirtualClock:
    """A monotonic clock a test advances by hand, and a `sleep` that follows it.

    `sleep` parks its coroutine until `advance` moves the clock past the deadline, so the
    observer's loop takes exactly one step per `advance` and the suite never waits for real time.
    """

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self._waiters: list[tuple[float, asyncio.Future[None]]] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters.append((self.now + max(0.0, float(seconds)), future))
        try:
            await future
        except asyncio.CancelledError:
            self._waiters = [item for item in self._waiters if item[1] is not future]
            raise

    def advance(self, seconds: float) -> None:
        """Move time forward and wake every sleeper whose deadline has passed."""
        self.now += seconds
        due = [item for item in self._waiters if item[0] <= self.now]
        self._waiters = [item for item in self._waiters if item[0] > self.now]
        for _, future in due:
            if not future.done():
                future.set_result(None)


async def settle(rounds: int = 50) -> None:
    """Let the observer's loop run to its next await, without moving the clock."""
    for _ in range(rounds):
        await asyncio.sleep(0)


class Harness:
    """An observer on fake inputs: a virtual clock, a frame the test pushes, a scripted client."""

    def __init__(
        self,
        store: NotesStore,
        *,
        config: Config | None = None,
        screen_lock: Callable[[], bool] | None = None,
        session: bool = True,
    ) -> None:
        self.store = store
        self.session = store.start_session() if session else None
        self.clock = VirtualClock()
        self.capture = FakeCapture()
        self.client = FakeClient()
        self.window: WindowInfo | None = WRITING_WINDOW
        self.window_error: BaseException | None = None
        self.observer = Observer(
            store,
            self.client,
            self.capture,
            active_window=self._active_window,
            config=Config() if config is None else config,
            clock=self.clock,
            sleep=self.clock.sleep,
            screen_lock=screen_lock,
        )

    def _active_window(self) -> WindowInfo | None:
        """The focused window, or the failure the test asked for."""
        if self.window_error is not None:
            raise self.window_error
        return self.window

    async def start(self) -> None:
        await self.observer.start()
        await settle()

    async def stop(self) -> None:
        await self.observer.stop()

    async def look(self, new_frame: Frame | None = None, *, seconds: float = 1.0) -> None:
        """Show `new_frame` (if given), move time by `seconds`, and let one look happen."""
        if new_frame is not None:
            self.capture.frame = new_frame
        self.clock.advance(seconds)
        await settle()

    async def static_for(self, seconds: float, *, bits: int = 0) -> None:
        """An unchanging screen: the same dHash in a new frame each minute, as capture delivers."""
        remaining = float(seconds)
        minute = 0
        while remaining > 0:
            step = min(60.0, remaining)
            await self.look(frame(bits=bits, shade=minute % 8), seconds=step)
            remaining -= step
            minute += 1


@pytest.fixture
def store(tmp_path):
    """A store of its own, with no startup purge."""
    with NotesStore(tmp_path / "notes.db", purge_on_open=False) as opened:
        yield opened


@pytest.fixture
def harness(store):
    """A watching-capable observer with one open session and nothing observed yet."""
    return Harness(store)


def texts(harness: Harness) -> list[str]:
    """Every note text of the harness's session, oldest first."""
    return [note.text for note in harness.store.notes(harness.session.id)]


# -- The helpers on their own ----------------------------------------------------------------


def test_a_frame_becomes_the_data_url_the_protocol_takes():
    data_url = frame_data_url(frame(bits=0))

    assert data_url.startswith("data:image/jpeg;base64,")
    parsed = protocol.Observe(id="observe-1", frame=data_url, previous=None)
    assert parsed.frame == data_url


def test_the_task_note_text_is_the_request_and_the_first_line_of_the_reply():
    assert task_note_text("open the invoice", "Done.\nA second line") == (
        "Did: open the invoice -> Done."
    )
    assert task_note_text("  ask \n something ", "\n\n  first  line  \nsecond") == (
        "Did: ask something -> first line"
    )
    assert task_note_text("anything", "   \n  ") == "Did: anything -> (no reply)"
    assert len(task_note_text("x" * 2000, "y" * 2000)) == TASK_NOTE_MAX_CHARS
    assert task_note_text("x" * 2000, "y" * 2000).endswith("…")


def test_similarity_is_difflib_and_first_line_skips_blank_lines():
    assert similarity("checked the inbox", "checked the inbox") == 1.0
    assert similarity("checked the inbox", "read the news") < DUPLICATE_RATIO
    assert first_line("\n\n  hello  world \nmore") == "hello world"
    assert first_line("") == ""


def test_the_hamming_distance_counts_differing_bits():
    assert hamming(0, 0) == 0
    assert hamming(0, 0b111111) == 6
    assert hamming(0b111111, 0) == 6


def test_the_constructor_is_the_exact_shape_the_controller_injects():
    """DB-20 builds `Observer(store, client, capture, active_window=…, config=…)` (05 §5.2)."""
    parameters = inspect.signature(Observer).parameters
    names = list(parameters)
    assert names[:3] == ["store", "client", "capture"]
    for name in names[:3]:
        assert parameters[name].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    for name in ("active_window", "config"):
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters[name].default is inspect.Parameter.empty
    assert parameters["clock"].default is time.monotonic
    assert parameters["sleep"].default is asyncio.sleep
    assert parameters["screen_lock"].default is None


def test_the_plans_numbers_are_the_ones_this_module_uses():
    """05 §5.2's numbers, pinned here so a change is a decision rather than a drift."""
    assert (CHANGE_HAMMING, PREVIOUS_HAMMING) == (6, 20)
    assert (HEARTBEAT_SECONDS, IDLE_SECONDS) == (300.0, 600.0)
    assert (RECENT_NOTES, DUPLICATE_RATIO) == (5, 0.9)


# -- Cadence (05 §5.2) -----------------------------------------------------------------------


async def test_the_first_changed_frame_is_observed_once_with_the_window_and_the_summary(harness):
    harness.store.set_summary(harness.session.id, "Writing the weekly note")

    await harness.start()
    await harness.look(frame(bits=0))

    assert len(harness.client.observes) == 1
    sent = harness.client.observes[0]
    assert sent["frame"].startswith("data:image/jpeg;base64,")
    assert sent["previous"] is None
    assert sent["active_window"] == WRITING_WINDOW
    assert sent["summary"] == "Writing the weekly note"


async def test_the_observation_carries_the_last_five_notes_oldest_first(harness):
    for index in range(RECENT_NOTES + 2):
        harness.store.add_note(f"note {index}", session_id=harness.session.id)

    await harness.start()
    await harness.look(frame(bits=0))

    assert harness.client.observes[0]["recent_notes"] == [
        f"note {index}" for index in range(2, RECENT_NOTES + 2)
    ]


async def test_the_gap_between_observations_is_observe_min_seconds(harness):
    await harness.start()
    await harness.look(frame(bits=0))
    assert len(harness.client.observes) == 1

    # A different frame five seconds later: changed, but inside the twenty-second gap.
    await harness.look(moved(), seconds=5.0)
    assert len(harness.client.observes) == 1

    # Another change, now past the gap.
    await harness.look(moved(shade=2), seconds=16.0)
    assert len(harness.client.observes) == 2


async def test_the_gap_follows_the_configured_interval(store):
    harness = Harness(store, config=Config(observe_interval_seconds=60))
    assert harness.observer.observe_min_seconds == 60

    await harness.start()
    await harness.look(frame(bits=0))
    await harness.look(moved(), seconds=30.0)
    assert len(harness.client.observes) == 1

    await harness.look(moved(shade=2), seconds=31.0)
    assert len(harness.client.observes) == 2


async def test_a_screen_that_did_not_move_is_not_observed(harness):
    await harness.start()
    await harness.look(frame(bits=0))
    for shade in (1, 2, 3):
        await harness.look(frame(bits=0, shade=shade), seconds=21.0)

    assert len(harness.client.observes) == 1


async def test_a_five_bit_change_is_not_a_change(harness):
    await harness.start()
    await harness.look(frame(bits=0))

    await harness.look(changed(5), seconds=21.0)

    assert len(harness.client.observes) == 1


async def test_a_six_bit_change_is_a_change(harness):
    await harness.start()
    await harness.look(frame(bits=0))

    await harness.look(changed(6), seconds=21.0)

    assert len(harness.client.observes) == 2


async def test_an_app_change_alone_is_enough_to_observe(harness):
    await harness.start()
    await harness.look(frame(bits=0))

    harness.window = WindowInfo(app="konsole", title="bash")
    await harness.look(frame(bits=0, shade=2), seconds=21.0)

    assert len(harness.client.observes) == 2
    assert harness.client.observes[1]["active_window"] == WindowInfo(app="konsole", title="bash")


async def test_a_small_change_sends_the_previous_frame_and_a_big_one_does_not(harness):
    await harness.start()
    await harness.look(frame(bits=0))

    small = moved(shade=1)
    await harness.look(small, seconds=21.0)
    assert len(harness.client.observes) == 2
    assert harness.client.observes[1]["previous"] == frame_data_url(frame(bits=0))

    big = frame(bits=(1 << 30) - 1, shade=2)
    await harness.look(big, seconds=21.0)
    assert len(harness.client.observes) == 3
    assert harness.client.observes[2]["previous"] is None
    assert hamming(small.dhash, big.dhash) > PREVIOUS_HAMMING


# -- Heartbeat (05 §5.2) ---------------------------------------------------------------------


async def test_a_static_screen_is_observed_every_five_minutes(harness):
    await harness.start()
    await harness.look(frame(bits=0))
    assert len(harness.client.observes) == 1

    await harness.static_for(HEARTBEAT_SECONDS - 60)  # four minutes of an unchanged screen
    assert len(harness.client.observes) == 1

    await harness.static_for(120)  # past the five-minute heartbeat
    assert len(harness.client.observes) == 2
    assert harness.client.observes[1]["previous"] == frame_data_url(frame(bits=0))


# -- The duplicate guard (05 §5.2) -----------------------------------------------------------


async def test_a_note_that_repeats_the_previous_one_is_dropped(harness):
    harness.client.note = ObservationNote(
        text="Checked the inbox and read two mails", activity="browsing", importance=1
    )
    await harness.start()
    await harness.look(frame(bits=0))
    assert texts(harness) == ["Checked the inbox and read two mails"]

    harness.client.note = ObservationNote(
        text="Checked the inbox and read two mails.", activity="browsing", importance=1
    )
    await harness.look(moved(), seconds=21.0)

    assert len(harness.client.observes) == 2  # asked…
    assert texts(harness) == ["Checked the inbox and read two mails"]  # …but not stored
    assert similarity(
        "Checked the inbox and read two mails", "Checked the inbox and read two mails."
    ) >= DUPLICATE_RATIO


async def test_a_note_the_model_skipped_stores_nothing(harness):
    harness.client.note = None
    harness.client.skip_reason = "unchanged"

    await harness.start()
    await harness.look(frame(bits=0))

    assert len(harness.client.observes) == 1
    assert texts(harness) == []


async def test_a_note_keeps_the_activity_app_and_importance_the_model_reported(harness):
    harness.client.note = ObservationNote(
        text="Searched the manual for the error code",
        activity="reading",
        importance=2,
        tags=["manual"],
    )
    await harness.start()
    await harness.look(frame(bits=0))

    (note,) = harness.store.notes(harness.session.id)
    assert (note.text, note.activity, note.app, note.importance, note.source, note.tags) == (
        "Searched the manual for the error code",
        "reading",
        "kate",  # the model gave no app, so the focused window's class is used
        2,
        "observer",
        ("manual",),
    )


# -- Compaction (05 §5.2) --------------------------------------------------------------------


async def test_the_twentieth_unfolded_note_compacts_the_session(harness):
    for index in range(19):
        harness.store.add_note(f"note {index}", session_id=harness.session.id)
    harness.store.set_summary(harness.session.id, "Before the compaction")
    harness.client.note = ObservationNote(
        text="the twentieth note", activity="coding", importance=1
    )

    await harness.start()
    await harness.look(frame(bits=0))

    assert len(harness.client.summarizes) == 1
    sent = harness.client.summarizes[0]
    assert len(sent["notes"]) == 20
    assert sent["notes"][-1].text == "the twentieth note"
    assert sent["summary"] == "Before the compaction"

    session = harness.store.get_session(harness.session.id)
    assert session.summary == harness.client.summary_reply
    assert session.summary_at is not None
    assert harness.store.unfolded_count(harness.session.id) == 0
    assert len(harness.store.notes(harness.session.id)) == 20  # folded, still there


async def test_the_nineteenth_note_does_not_compact_yet(harness):
    for index in range(18):
        harness.store.add_note(f"note {index}", session_id=harness.session.id)
    harness.client.note = ObservationNote(text="the nineteenth", activity="coding", importance=1)

    await harness.start()
    await harness.look(frame(bits=0))

    assert harness.client.summarizes == []
    assert harness.store.unfolded_count(harness.session.id) == 19


async def test_a_compaction_that_returns_nothing_keeps_the_notes_unfolded(harness):
    for index in range(19):
        harness.store.add_note(f"note {index}", session_id=harness.session.id)
    harness.store.set_summary(harness.session.id, "Before")
    harness.client.summary_reply = "   "
    harness.client.note = ObservationNote(text="the twentieth", activity="coding", importance=1)

    await harness.start()
    await harness.look(frame(bits=0))

    assert len(harness.client.summarizes) == 1
    assert harness.store.get_session(harness.session.id).summary == "Before"
    assert harness.store.unfolded_count(harness.session.id) == 20


async def test_a_failed_compaction_does_not_stop_the_observer(harness):
    for index in range(19):
        harness.store.add_note(f"note {index}", session_id=harness.session.id)
    harness.client.summarize_error = NotConnectedError("no session")
    harness.client.note = ObservationNote(text="the twentieth", activity="coding", importance=1)

    await harness.start()
    await harness.look(frame(bits=0))
    assert len(harness.client.summarizes) == 1
    assert harness.store.unfolded_count(harness.session.id) == 20

    harness.client.summarize_error = None
    harness.client.note = ObservationNote(text="the twenty-first", activity="coding", importance=1)
    await harness.look(moved(), seconds=21.0)

    assert len(harness.client.summarizes) == 2
    assert harness.store.unfolded_count(harness.session.id) == 0


# -- Idle (05 §5.2) --------------------------------------------------------------------------


async def test_ten_minutes_without_a_change_write_one_idle_note_and_stop(harness):
    await harness.start()
    await harness.look(frame(bits=0))
    observed = len(harness.client.observes)

    await harness.static_for(IDLE_SECONDS)

    idle = [note for note in harness.store.notes(harness.session.id) if note.activity == IDLE_ACTIVITY]
    assert [note.text for note in idle] == [IDLE_NOTE_TEXT]
    assert idle[0].app == "kate"
    assert idle[0].source == "observer"
    # The five-minute heartbeat before it, then silence.
    assert len(harness.client.observes) == observed + 1

    await harness.static_for(IDLE_SECONDS)

    idle = [note for note in harness.store.notes(harness.session.id) if note.activity == IDLE_ACTIVITY]
    assert len(idle) == 1
    assert len(harness.client.observes) == observed + 1


async def test_a_source_that_hands_back_the_same_frame_still_hearts_beats_and_notes_idle(harness):
    """`FakePlatform` paints on demand, so a static screen keeps handing back one frame object.

    Every decision is taken from the dHash and the clock, so the heartbeat and the idle timer run
    even though no new frame object ever arrives (05 §5.2).
    """
    await harness.start()
    await harness.look(frame(bits=0))  # the one frame this source will ever hand back
    assert len(harness.client.observes) == 1

    for _ in range(5):  # five minutes of looking at that same object
        await harness.look(seconds=60.0)
    assert len(harness.client.observes) == 2  # the heartbeat

    for _ in range(5):
        await harness.look(seconds=60.0)
    idle = [note for note in harness.store.notes(harness.session.id) if note.activity == IDLE_ACTIVITY]
    assert [note.text for note in idle] == [IDLE_NOTE_TEXT]


async def test_a_change_after_idle_starts_observing_again(harness):
    await harness.start()
    await harness.look(frame(bits=0))
    await harness.static_for(IDLE_SECONDS)
    observed = len(harness.client.observes)

    await harness.look(moved(), seconds=1.0)

    assert len(harness.client.observes) == observed + 1


async def test_the_idle_note_needs_an_open_session(harness):
    await harness.start()
    await harness.look(frame(bits=0))
    harness.store.end_session()

    await harness.static_for(IDLE_SECONDS)

    assert texts(harness) == []


# -- Pause and resume (05 §5.4) --------------------------------------------------------------


async def test_a_paused_observer_looks_at_nothing(harness):
    await harness.start()
    harness.observer.pause(15)
    assert harness.observer.paused

    await harness.look(frame(bits=0))
    await harness.look(moved(), seconds=30.0)
    assert harness.client.observes == []

    harness.clock.advance(15 * 60)  # the fifteen minutes run out
    await settle()

    assert not harness.observer.paused
    assert len(harness.client.observes) == 1  # the frame on screen is looked at again


async def test_pause_without_minutes_lasts_until_resume(harness):
    await harness.start()
    harness.observer.pause()
    assert harness.observer.paused

    await harness.look(frame(bits=0))
    harness.clock.advance(6 * 60 * 60)
    await settle()
    assert harness.observer.paused
    assert harness.client.observes == []

    harness.observer.resume()
    assert not harness.observer.paused
    await harness.look()
    assert len(harness.client.observes) == 1


def test_a_pause_lasts_a_positive_number_of_minutes(harness):
    with pytest.raises(ValueError):
        harness.observer.pause(0)
    with pytest.raises(ValueError):
        harness.observer.pause(-5)


# -- The screen lock (05 §5.2, 06 §6.1) ------------------------------------------------------


async def test_a_locked_screen_stops_observing_until_it_is_unlocked(store):
    state = {"locked": True}
    harness = Harness(store, screen_lock=lambda: state["locked"])

    await harness.start()
    await harness.look(frame(bits=0))
    assert harness.observer.locked
    assert harness.client.observes == []

    state["locked"] = False
    await harness.look(moved(shade=2))

    assert not harness.observer.locked
    assert len(harness.client.observes) == 1


def test_without_a_lock_source_the_screen_is_never_locked(harness):
    assert harness.observer.screen_lock is None
    assert harness.observer.locked is False


async def test_a_lock_source_wired_after_construction_is_honoured(harness):
    state = {"locked": True}
    harness.observer.screen_lock = lambda: state["locked"]

    await harness.start()
    await harness.look(frame(bits=0))
    assert harness.observer.locked
    assert harness.client.observes == []

    state["locked"] = False
    await harness.look(moved(shade=2))
    assert len(harness.client.observes) == 1


async def test_a_lock_source_that_fails_counts_as_locked(store):
    def broken() -> bool:
        raise RuntimeError("no session bus")

    harness = Harness(store, screen_lock=broken)
    await harness.start()
    await harness.look(frame(bits=0))

    assert harness.observer.locked
    assert harness.client.observes == []


# -- Privacy (06 §6.3) -----------------------------------------------------------------------


@pytest.mark.parametrize("window", [PRIVATE_WINDOW, INCOGNITO_WINDOW])
async def test_a_private_window_is_never_looked_at(harness, window):
    harness.window = window
    await harness.start()
    await harness.look(frame(bits=0))
    await harness.look(frame(bits=(1 << 30) - 1, shade=1), seconds=21.0)

    assert harness.client.observes == []
    assert texts(harness) == []


async def test_observing_resumes_with_the_next_frame_after_the_private_window_closes(harness):
    harness.window = PRIVATE_WINDOW
    await harness.start()
    await harness.look(frame(bits=0))

    harness.window = WRITING_WINDOW
    await harness.look(moved())

    assert len(harness.client.observes) == 1


async def test_an_unknown_active_window_skips_the_frame(harness):
    await harness.start()
    harness.window_error = RuntimeError("the KWin helper is not running")

    await harness.look(frame(bits=0))

    assert harness.client.observes == []


# -- Looking on demand -----------------------------------------------------------------------


async def test_observe_now_ignores_the_gap_and_an_unchanged_screen(harness):
    await harness.start()
    await harness.look(frame(bits=0))
    assert len(harness.client.observes) == 1
    harness.client.note = ObservationNote(
        text="a note on demand", activity="reading", importance=2
    )

    note = await harness.observer.observe_now()

    assert len(harness.client.observes) == 2
    assert note is not None
    assert (note.text, note.source, note.activity) == ("a note on demand", "observer", "reading")


@pytest.mark.parametrize("reason", ["paused", "locked", "private"])
async def test_observe_now_still_respects_pause_lock_and_privacy(store, reason):
    state = {"locked": reason == "locked"}
    harness = Harness(store, screen_lock=lambda: state["locked"])
    harness.capture.frame = frame(bits=0)
    harness.window = PRIVATE_WINDOW if reason == "private" else WRITING_WINDOW
    if reason == "paused":
        harness.observer.pause()

    assert await harness.observer.observe_now() is None
    assert harness.client.observes == []


async def test_observe_now_without_a_frame_does_nothing(harness):
    assert await harness.observer.observe_now() is None
    assert harness.client.observes == []


# -- The task note (05 §5.2) -----------------------------------------------------------------


async def test_a_driving_turn_leaves_one_task_note(harness):
    note = harness.observer.note_task_turn(
        "save the file as bee.txt", "Saved it as /tmp/bee.txt.\nAnything else?"
    )

    assert note is not None
    assert note.text == "Did: save the file as bee.txt -> Saved it as /tmp/bee.txt."
    assert note.source == "task"
    assert note.app == "kate"
    assert texts(harness) == [note.text]


def test_a_task_note_without_a_reply_says_so(harness):
    note = harness.observer.note_task_turn("do the thing", "")

    assert note is not None
    assert note.text == "Did: do the thing -> (no reply)"


def test_a_task_note_needs_an_open_session(harness):
    harness.store.end_session()

    assert harness.observer.note_task_turn("do the thing", "Done.") is None
    assert texts(harness) == []


# -- Lifecycle -------------------------------------------------------------------------------


async def test_nothing_is_observed_before_start_or_after_stop(harness):
    harness.capture.frame = frame(bits=0)
    await harness.look(seconds=1.0)
    assert harness.client.observes == []

    await harness.start()
    assert harness.observer.started
    await harness.look(seconds=1.0)
    assert len(harness.client.observes) == 1

    await harness.stop()
    assert not harness.observer.started
    await harness.look(moved(shade=2), seconds=21.0)
    assert len(harness.client.observes) == 1


async def test_starting_twice_and_stopping_twice_are_harmless(harness):
    await harness.start()
    await harness.observer.start()
    await harness.look(frame(bits=0))
    assert len(harness.client.observes) == 1

    await harness.stop()
    await harness.observer.stop()
    assert not harness.observer.started


async def test_starting_again_observes_the_first_frame_even_if_nothing_moved(harness):
    await harness.start()
    await harness.look(frame(bits=0))
    await harness.stop()

    await harness.start()  # a new watch begins, and with it a new session
    await harness.look(frame(bits=0, shade=1))

    assert len(harness.client.observes) == 2


async def test_no_open_session_means_no_observation(harness):
    harness.store.end_session()

    await harness.start()
    await harness.look(frame(bits=0))

    assert harness.client.observes == []


@pytest.mark.parametrize("error", [NotConnectedError("no session to Biflok"), RuntimeError("boom")])
async def test_a_failing_request_does_not_stop_the_observer(harness, error):
    harness.client.observe_error = error

    await harness.start()
    await harness.look(frame(bits=0))
    assert len(harness.client.observes) == 1

    harness.client.observe_error = None
    harness.client.note = ObservationNote(text="still working", activity="coding", importance=1)
    await harness.look(moved(), seconds=21.0)

    assert len(harness.client.observes) == 2
    assert texts(harness) == ["still working"]


# -- The seams app.py really wires ------------------------------------------------------------


async def test_a_platform_is_enough_of_a_frame_source(store):
    """`app.create_observer` passes the platform as `capture`; `latest_frame()` is all it needs."""
    window = WindowInfo(app="kate", title="notes.txt — Kate")
    platform = FakePlatform(active_window=window)
    await platform.start(None)
    store.start_session()
    clock = VirtualClock()
    client = FakeClient()
    observer = Observer(
        store,
        client,
        platform,
        active_window=platform.active_window,
        config=Config(),
        clock=clock,
        sleep=clock.sleep,
    )

    await observer.start()
    await settle()
    clock.advance(1.0)
    await settle()
    await observer.stop()

    assert len(client.observes) == 1
    assert client.observes[0]["active_window"] == window
    assert client.observes[0]["frame"].startswith("data:image/jpeg;base64,")


# -- 06 §6.5: no frame bytes and no note text in the log -------------------------------------


async def test_no_frame_and_no_note_text_reaches_a_log(store, caplog):
    note_text = "Pasted the quarterly figures into the spreadsheet"
    request = "put the quarterly figures in the spreadsheet"
    reply = "Done, the spreadsheet has them now"

    harness = Harness(store)
    for index in range(19):  # so the compaction runs inside the window too
        store.add_note(f"note {index}", session_id=harness.session.id)
    harness.client.note = ObservationNote(text=note_text, activity="coding", importance=1)
    caplog.set_level(logging.DEBUG)

    await harness.start()
    first = frame(bits=0)
    await harness.look(first)
    assert harness.client.observes

    # The same note again: the duplicate guard drops it, and that is logged too.
    second = moved()
    await harness.look(second, seconds=21.0)
    # A task note carrying the request and the reply.
    harness.observer.note_task_turn(request, reply)
    # And an idle spell, so its note is written inside the capture window.
    await harness.static_for(IDLE_SECONDS, bits=second.dhash)

    logged = caplog.text
    payload = base64.b64encode(first.jpeg).decode("ascii")
    assert logged, "the observer logs its decisions at DEBUG"
    assert "data:image" not in logged
    assert payload[:40] not in logged
    assert not BASE64_PAYLOAD.search(logged)
    assert note_text not in logged
    assert request not in logged
    assert reply not in logged
    for record in caplog.records:
        assert "data:image" not in record.getMessage()
        assert record.exc_info is None  # no traceback that could quote a frame
