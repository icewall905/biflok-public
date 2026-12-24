"""Voice: push-to-talk in, spoken replies out (04 §4.6).

The user holds **talk** (``Meta+Shift+Space``, DB-15). While it is held, `Recorder` reads 16 kHz
mono 16-bit blocks from the microphone on its own thread, keeps them in memory and hands every
block's RMS to the overlay's meter. Releasing it stops the stream and turns the samples into WAV
bytes — never a file (06 §6.5). `Transcriber` POSTs those bytes to `/v1/desktop/transcribe` and
answers with `{text, language}` (02's "Speech" section). `PushToTalk` wires the two together and
emits one `Utterance` per press; `Utterance.send` is what the "send immediately" setting
(`config.send_immediately`, on by default) says the caller should do — the controller either sends
it as a turn or puts the text in the input box. `Player` fetches `/v1/desktop/speak` and hands the
audio to a `Playback` transport, which is `QtPlayback` (`QMediaPlayer`) in the app; `Player.stop()`
is STOP's other half, so the shortcut silences a reply the same way it cancels a turn.

**The token.** `client.py` exposes no HTTP request helper: `BiflokClient`'s `_open`, `_handshake`
and `_request` are WebSocket methods and its token is the private `_token`. So this module does not
copy that machinery and does not read the client's token. `Transcriber` and `Player` take the
`base_url` and the `token` the controller already built the client with (`secrets.get_token()`),
run the token through `secrets.validate_token` exactly as `BiflokClient.__init__` does, put it in
exactly one `Authorization` header, and scrub every message they raise with `secrets.redact`. The
URL rules are the client's too: `speech_url` derives both endpoints from `client.desktop_url`, so a
plain `http://` is refused for any host but this machine (06 §6.5). If `BiflokClient` ever grows an
`http_post()`, pass it as `transport=` and the token stops being this module's business at all.

**What must never be logged** (06 §6.5): audio bytes, the transcript, the reply text and the
token. Nothing here logs a sample, a word or a body; the lines this module writes carry durations,
sizes, status codes, English descriptions and exception *type names* only. `tests/test_voice.py`
runs a whole press → transcribe → speak cycle with `caplog` at DEBUG and fails if any of them
appears.

**No devices in tests.** `Recorder` reads through an `AudioBackend` (`SoundDeviceBackend` is the
real one, and `sounddevice` is imported on first use so a machine without PortAudio still runs the
app's other parts), and `Player` plays through a `Playback`. Tests inject a backend that yields
known frames and a transport that records what it is asked, so nothing needs a microphone, a
speaker or a network.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import ssl
import threading
import urllib.error
import urllib.request
import wave
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit, urlunsplit

import numpy as np

from . import __version__
from .client import DESKTOP_PATH, BiflokError, desktop_url
from .platform.base import Signal
from .secrets import SecretError, redact, validate_token

log = logging.getLogger(__name__)

#: What the app records (04 §4.6, 02 "Speech"): 16 kHz, one channel, 16-bit samples.
SAMPLE_RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH = 2

#: Full scale of an int16 sample, so a level is 0.0–1.0 of what the meter can show.
FULL_SCALE = 32_768.0

#: The hard stop: 02 lets a recording be at most 60 s, and the server refuses more.
MAX_RECORD_SECONDS = 60.0

#: One read from the microphone: 64 ms at 16 kHz. Also how late a release can be.
BLOCK_FRAMES = 1_024

#: How long a release waits for the reading thread to notice. One block is 64 ms.
JOIN_TIMEOUT_SECONDS = 2.0

#: How long Biflok has to answer a transcribe or a speak request.
SPEECH_TIMEOUT_SECONDS = 60.0

#: The most of a response this module will hold (a reply's audio, a refusal's text).
MAX_RESPONSE_BYTES = 16 * 1024 * 1024

#: The two routes, exactly as 02 writes them.
TRANSCRIBE_PATH = "/v1/desktop/transcribe"
SPEAK_PATH = "/v1/desktop/speak"

#: The `Content-Type` a recording is posted with; the server reads the raw body.
WAV_CONTENT_TYPE = "audio/wav"

#: How much of a server's refusal is repeated in a message.
REFUSAL_MAX_CHARS = 200

#: The extensions `QtPlayback` hints `QMediaPlayer` with, per sniffed magic number.
AUDIO_HINTS = (
    (b"RIFF", "wav"),
    (b"ID3", "mp3"),
    (b"OggS", "ogg"),
    (b"fLaC", "flac"),
)
DEFAULT_AUDIO_HINT = "wav"

#: `QMediaPlayer.PlaybackState.PlayingState`, so the fake-player path needs no QtMultimedia.
QT_PLAYING_STATE = 1

#: Why a recording ended, as the recorder's stop listeners hear it.
STOP_RELEASED = "released"
STOP_FULL = "full"
STOP_FAILED = "failed"

#: A meter reading, 0.0–1.0 of full scale; the overlay scales it to a bar.
LevelHandler = Callable[[float], None]

#: Why a recording ended, one of `STOP_RELEASED` / `STOP_FULL` / `STOP_FAILED`.
StopHandler = Callable[[str], None]


class VoiceError(BiflokError):
    """Something about voice failed. The message never quotes audio, text or the token."""


class AudioUnavailableError(VoiceError):
    """There is no usable microphone: no backend, no PortAudio, or no input device."""


class TranscribeError(VoiceError):
    """Biflok did not turn the recording into text."""


class SpeakError(VoiceError):
    """Biflok did not answer with audio for a reply."""


class PlaybackUnavailableError(VoiceError):
    """There is no Qt multimedia to play a reply with."""


# -- The microphone and the speaker seams ---------------------------------------------------


class AudioStream(Protocol):
    """One open input stream: blocks of mono 16-bit little-endian samples, and a close."""

    def read(self, frames: int) -> bytes:
        """Return the next `frames` samples (fewer only at the end), or raise/return empty."""
        ...

    def close(self) -> None:
        """Release the device. Safe to call twice and after a failed read."""
        ...


class AudioBackend(Protocol):
    """Whatever opens the microphone; `SoundDeviceBackend` in the app, a fake in the tests."""

    def open(self, *, samplerate: int, channels: int, blocksize: int) -> AudioStream:
        """Start capturing at `samplerate` and answer with the open stream."""
        ...


class Playback(Protocol):
    """What plays audio bytes: `QtPlayback` in the app, a fake in the tests."""

    def play(self, audio: bytes) -> None:
        """Start playing `audio`, stopping whatever was playing."""
        ...

    def stop(self) -> None:
        """Stop and release the audio source. Safe when nothing is playing."""
        ...


class _SoundDeviceStream:
    """`sounddevice.InputStream` in blocking mode, as an `AudioStream` (PortAudio's thread)."""

    __slots__ = ("_stream",)

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def read(self, frames: int) -> bytes:
        """Read `frames` samples; a dropped block is noted and then ignored."""
        data, overflowed = self._stream.read(frames)
        if overflowed:
            # The block was delivered anyway; a line with no audio in it is enough.
            log.debug("voice: the microphone reported an overflow")
        # (frames, channels) int16, one channel, little-endian as a WAV must be. On an x86
        # numpy the `astype` is a no-op, so a block is not copied on its way out.
        return data.reshape(-1).astype("<i2", copy=False).tobytes()

    def close(self) -> None:
        """Stop and close the PortAudio stream, swallowing a device that already went away."""
        with contextlib.suppress(Exception):
            self._stream.stop()
        with contextlib.suppress(Exception):
            self._stream.close()


class SoundDeviceBackend:
    """The real microphone: `sounddevice`, imported on first use so tests need no PortAudio.

    `sounddevice` is imported here rather than at module import because loading PortAudio can
    fail on a machine (or in a shell) whose libraries do not match, and that must break the
    microphone, not the app: `open()` turns it into `AudioUnavailableError`, whose message names
    the exception type and never a device.
    """

    __slots__ = ()

    def open(self, *, samplerate: int, channels: int, blocksize: int) -> AudioStream:
        """Open a blocking 16-bit input stream on the default device."""
        try:
            import sounddevice
        except (ImportError, OSError) as error:
            raise AudioUnavailableError(
                "the microphone is unavailable: sounddevice/PortAudio could not be loaded "
                f"({type(error).__name__}). Install python3-sounddevice and try again."
            ) from None
        try:
            stream = sounddevice.InputStream(
                samplerate=samplerate,
                channels=channels,
                dtype="int16",
                blocksize=blocksize,
            )
            stream.start()
        except Exception as error:  # noqa: BLE001 - PortAudio has its own exception type
            raise AudioUnavailableError(
                "the microphone could not be opened "
                f"({type(error).__name__}); is an input device available?"
            ) from None
        return _SoundDeviceStream(stream)


# -- The recording ---------------------------------------------------------------------------


def level_of(block: bytes) -> float:
    """The RMS of one int16 block as 0.0–1.0 of full scale, for the overlay's meter."""
    usable = len(block) - (len(block) % SAMPLE_WIDTH)
    if usable <= 0:
        return 0.0
    samples = np.frombuffer(block[:usable], dtype="<i2")
    if samples.size == 0:
        return 0.0
    mean_square = float(np.mean(samples.astype(np.float64) ** 2))
    return min(1.0, (mean_square**0.5) / FULL_SCALE)


def wav_bytes(
    pcm: bytes,
    *,
    sample_rate: int = SAMPLE_RATE,
    channels: int = CHANNELS,
    sample_width: int = SAMPLE_WIDTH,
) -> bytes:
    """Wrap `pcm` in a RIFF/WAVE header: 16 kHz, mono, 16-bit, in memory only (04 §4.6)."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(sample_width)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


class Recorder:
    """Record while the talk key is held: 16 kHz mono in memory, 60 s at most (04 §4.6).

    `start()` opens the stream and reads it on a thread of its own — the Qt loop must never block
    on a device — and `finish()` stops it and answers with WAV bytes. Every block's RMS goes to
    the level listeners, delivered through the event loop when one is bound (`bind_loop`, or the
    first `start()` inside a running loop) so a meter is updated on the loop's thread.

    The 60 s cap is a hard stop: the loop never reads past `max_seconds * sample_rate` frames, so a
    key held down longer produces exactly 60 s, `full` becomes True and the stop listeners hear
    `STOP_FULL` for the overlay to show. Nothing is ever written to disk; the samples live in this
    object's buffer until `finish()` hands them back as WAV bytes.

    A failure inside the device (a mic that disappears, a stream that ends) is not raised out of a
    hotkey slot: `start()` answers False, `last_error` says why in a line with no audio in it, and
    the stop listeners hear `STOP_FAILED`.

    `full`, `stop_reason` and `last_seconds` describe the last finished recording until the next
    `start()`, which is what the overlay reads while it puts the transcript into the input box.
    """

    def __init__(
        self,
        backend: AudioBackend | None = None,
        *,
        sample_rate: int = SAMPLE_RATE,
        channels: int = CHANNELS,
        max_seconds: float = MAX_RECORD_SECONDS,
        block_frames: int = BLOCK_FRAMES,
    ) -> None:
        if channels != CHANNELS:
            raise ValueError("the Desktop app records one channel, as 02's speech routes expect")
        if sample_rate < 1:
            raise ValueError(f"a sample rate must be positive, not {sample_rate}")
        if not 0 < max_seconds <= MAX_RECORD_SECONDS:
            raise ValueError(
                f"a recording may be longer than 0 s and at most {MAX_RECORD_SECONDS:g} s, "
                f"not {max_seconds:g}"
            )
        if block_frames < 1:
            raise ValueError(f"a block must hold at least one frame, not {block_frames}")
        self._backend = backend if backend is not None else SoundDeviceBackend()
        self._sample_rate = int(sample_rate)
        self._channels = int(channels)
        self._max_seconds = float(max_seconds)
        self._block_frames = int(block_frames)
        self._frame_bytes = SAMPLE_WIDTH * self._channels
        self._limit_frames = int(round(self._max_seconds * self._sample_rate))
        self._pcm = bytearray()
        self._frames = 0
        self._cancelled = False
        self._full = False
        self._recording = False
        self._stop_reason = STOP_RELEASED
        self._lock = threading.Lock()
        self._released = threading.Event()
        self._stream: AudioStream | None = None
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._level_listeners: list[LevelHandler] = []
        self._stop_listeners: list[StopHandler] = []
        self._last_seconds = 0.0
        self.last_error: str | None = None

    # -- What the caller reads ---------------------------------------------------------------

    @property
    def recording(self) -> bool:
        """Whether the microphone is being read right now."""
        return self._recording

    @property
    def full(self) -> bool:
        """Whether the last (or running) recording stopped at the `max_seconds` cap."""
        return self._full

    @property
    def stop_reason(self) -> str:
        """Why the last recording ended: `released`, `full` or `failed`."""
        return self._stop_reason

    @property
    def sample_rate(self) -> int:
        """The sample rate every recording is made at (16000 in the app)."""
        return self._sample_rate

    @property
    def max_seconds(self) -> float:
        """The hard stop: the longest recording this recorder makes (60 s in the app)."""
        return self._max_seconds

    @property
    def last_seconds(self) -> float:
        """How long the recording `finish()` last handed back lasted, in seconds."""
        return self._last_seconds

    # -- Listeners ---------------------------------------------------------------------------

    def bind_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        """Deliver levels and stop reasons on `loop`'s thread; None calls them where they are.

        The reading thread must not touch a Qt widget, so the app binds the running loop (qasync's
        in the app) and the listeners run as loop callbacks.
        """
        self._loop = loop

    def add_level_listener(self, callback: LevelHandler) -> None:
        """Hear every block's RMS, 0.0–1.0, while recording."""
        if callback not in self._level_listeners:
            self._level_listeners.append(callback)

    def remove_level_listener(self, callback: LevelHandler) -> None:
        """Stop hearing levels; an unknown callback is a no-op."""
        with contextlib.suppress(ValueError):
            self._level_listeners.remove(callback)

    def add_stop_listener(self, callback: StopHandler) -> None:
        """Hear why a recording ended (`released`, `full` or `failed`)."""
        if callback not in self._stop_listeners:
            self._stop_listeners.append(callback)

    def remove_stop_listener(self, callback: StopHandler) -> None:
        """Stop hearing stop reasons; an unknown callback is a no-op."""
        with contextlib.suppress(ValueError):
            self._stop_listeners.remove(callback)

    # -- Lifecycle ---------------------------------------------------------------------------

    def start(self) -> bool:
        """Open the microphone and start capturing; False (with `last_error`) when it cannot.

        Pressing the talk key twice without a release is a no-op, not a second stream.
        """
        previous = self._thread
        if previous is not None and previous.is_alive():
            self.last_error = "a recording is already running"
            return False
        if previous is not None:
            previous.join(JOIN_TIMEOUT_SECONDS)
            if previous.is_alive():  # pragma: no cover - needs a device that never returns
                self.last_error = "the previous recording has not stopped yet"
                return False
        if self._loop is None:
            with contextlib.suppress(RuntimeError):
                self._loop = asyncio.get_running_loop()
        self._reset()
        try:
            self._stream = self._backend.open(
                samplerate=self._sample_rate,
                channels=self._channels,
                blocksize=self._block_frames,
            )
        except VoiceError as error:
            self.last_error = redact(str(error))
            log.warning("voice: cannot record: %s", self.last_error)
            return False
        except Exception as error:  # noqa: BLE001 - a backend of any shape may fail here
            self.last_error = f"the microphone could not be opened ({type(error).__name__})"
            log.warning("voice: %s", self.last_error)
            return False
        self.last_error = None
        self._recording = True
        self._thread = threading.Thread(
            target=self._capture, name="biflok-voice-recorder", daemon=True
        )
        self._thread.start()
        log.info("voice: recording at %s Hz, at most %g s", self._sample_rate, self._max_seconds)
        return True

    def finish(self) -> bytes | None:
        """Stop recording and answer with WAV bytes; None when nothing was captured."""
        self._stop_capture()
        with self._lock:
            pcm = bytes(self._pcm)
            frames = self._frames
            cancelled = self._cancelled
            full = self._full
            self._pcm.clear()
            self._frames = 0
        self._last_seconds = frames / self._sample_rate if frames else 0.0
        if cancelled:
            log.info("voice: the recording was cancelled")
            return None
        if not pcm or not frames:
            log.info("voice: the recording was empty")
            return None
        audio = wav_bytes(pcm, sample_rate=self._sample_rate, channels=self._channels)
        log.info(
            "voice: recorded %.2f s of audio%s, %s WAV bytes",
            self._last_seconds,
            " (the 60 s cap)" if full else "",
            len(audio),
        )
        return audio

    def cancel(self) -> None:
        """Stop recording and throw the samples away (STOP, or a window closing)."""
        self._cancelled = True
        self._stop_capture()
        with self._lock:
            self._pcm.clear()
            self._frames = 0

    def close(self) -> None:
        """Stop and release everything; safe to call twice."""
        self.cancel()

    # -- The capture thread ------------------------------------------------------------------

    def _capture(self) -> None:
        """Read blocks until release, the cap or a failure, then close the stream."""
        stream = self._stream
        reason = STOP_FAILED
        try:
            while not self._released.is_set():
                with self._lock:
                    remaining = self._limit_frames - self._frames
                if remaining <= 0:
                    with self._lock:
                        self._full = True
                    reason = STOP_FULL
                    break
                wanted = min(self._block_frames, remaining)
                block = self._read(stream, wanted)
                if block is None:
                    reason = STOP_FAILED
                    break
                if not block:
                    self.last_error = "the microphone returned no audio"
                    log.warning("voice: the microphone returned no audio")
                    reason = STOP_FAILED
                    break
                # The cap is this module's, not the device's: a backend that hands back more
                # frames than it was asked for cannot push a recording past 60 s.
                frames = min(len(block) // self._frame_bytes, remaining)
                if frames <= 0:
                    reason = STOP_FAILED
                    break
                with self._lock:
                    self._pcm += block[: frames * self._frame_bytes]
                    self._frames += frames
                self._emit(level_of(block), self._level_listeners)
            else:
                reason = STOP_RELEASED
        finally:
            if stream is not None:
                stream.close()
            self._recording = False
            self._stop_reason = reason
            if reason == STOP_FULL:
                log.info("voice: recording stopped at the %g s cap", self._max_seconds)
            self._emit(reason, self._stop_listeners)

    def _read(self, stream: AudioStream | None, frames: int) -> bytes | None:
        """One block from the device; None when reading failed (the reason is in `last_error`)."""
        if stream is None:  # pragma: no cover - start() opens the stream before the thread
            self.last_error = "the microphone is not open"
            return None
        try:
            return stream.read(frames)
        except Exception as error:  # noqa: BLE001 - a device can fail in its own type
            self.last_error = f"the microphone stopped ({type(error).__name__})"
            log.warning("voice: the microphone stopped (%s)", type(error).__name__)
            return None

    def _stop_capture(self) -> None:
        """Ask the capture thread to end and wait for it (one block at most)."""
        self._released.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(JOIN_TIMEOUT_SECONDS)
            if thread.is_alive():  # pragma: no cover - needs a device that never returns
                log.warning("voice: the microphone did not stop within %g s", JOIN_TIMEOUT_SECONDS)
        self._recording = False
        self._stream = None

    def _reset(self) -> None:
        """Forget the last recording so a press starts clean."""
        with self._lock:
            self._pcm.clear()
            self._frames = 0
        self._cancelled = False
        self._full = False
        self._recording = False
        self._stop_reason = STOP_RELEASED
        self._released.clear()

    def _emit(self, value: Any, listeners: Sequence[Any]) -> None:
        """Hand `value` to `listeners`, on the loop's thread when one is bound."""
        if not listeners:
            return
        loop = self._loop
        if loop is None or loop.is_closed() or not loop.is_running():
            for callback in tuple(listeners):
                _safely(callback, value)
            return
        with contextlib.suppress(RuntimeError):  # pragma: no cover - the loop closed in between
            loop.call_soon_threadsafe(_deliver, tuple(listeners), value)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"Recorder({self._sample_rate} Hz, max {self._max_seconds:g} s, "
            f"recording={self._recording})"
        )


def _deliver(listeners: Sequence[Any], value: Any) -> None:
    """Loop-thread side of `Recorder._emit`."""
    for callback in listeners:
        _safely(callback, value)


def _safely(callback: Callable[[Any], None], value: Any) -> None:
    """Call one listener; a broken meter must not stop the recording."""
    try:
        callback(value)
    except Exception:  # noqa: BLE001 - a listener's failure is not the recorder's
        log.warning("voice: a listener failed (%s)", type(callback).__name__)


# -- HTTPS to the two speech routes ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """One answer from Biflok: its status, its body and the type it came as."""

    status: int
    body: bytes = b""
    content_type: str = ""

    @property
    def ok(self) -> bool:
        """Whether the request succeeded (2xx)."""
        return 200 <= self.status < 300


class HttpTransport(Protocol):
    """One HTTP exchange; `https_transport` is the real one, a fake is what tests pass."""

    async def __call__(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes,
        timeout: float,
    ) -> HttpResponse:
        """Send one request and answer with the response, whatever its status."""
        ...


def speech_url(base: str, route: str) -> str:
    """The HTTPS URL for a speech `route`, from the Biflok URL a user typed (06 §6.5).

    The scheme, host, credentials and query rules are `client.desktop_url`'s — the same function
    the WebSocket uses — so `http://` is refused for anything but this machine and a URL can never
    carry a secret. The socket's scheme and path become the HTTP ones:
    `https://biflok.example` → `https://biflok.example/v1/desktop/transcribe`.
    """
    if not route.startswith("/"):
        raise ValueError(f"a route starts with a slash, not {route!r}")
    socket_url = desktop_url(base)
    parts = urlsplit(socket_url)
    path = parts.path
    if path.endswith(DESKTOP_PATH):
        path = path[: -len(DESKTOP_PATH)]
    return urlunsplit(
        ("https" if parts.scheme == "wss" else "http", parts.netloc, f"{path}{route}", "", "")
    )


async def https_transport(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes = b"",
    timeout: float = SPEECH_TIMEOUT_SECONDS,
) -> HttpResponse:
    """The real transport: one request on a worker thread, with TLS verified by the stdlib."""
    return await asyncio.to_thread(
        _request_at_once, method, url, dict(headers or {}), body, timeout
    )


def _request_at_once(
    method: str, url: str, headers: dict[str, str], body: bytes, timeout: float
) -> HttpResponse:
    """`urllib` off the event loop; the token rides in the header the caller built."""
    request = urllib.request.Request(
        url, data=body if body else None, headers=headers, method=method
    )
    context = ssl.create_default_context() if url.startswith("https://") else None
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as answer:
            return HttpResponse(
                status=int(answer.status),
                body=_bounded_read(answer),
                content_type=answer.headers.get_content_type() if answer.headers else "",
            )
    except urllib.error.HTTPError as error:
        return HttpResponse(
            status=error.code,
            body=_bounded_read(error),
            content_type=error.headers.get_content_type() if error.headers else "",
        )
    except (urllib.error.URLError, OSError, ValueError) as error:
        host = urlsplit(url).hostname or "Biflok"
        raise VoiceError(f"cannot reach {host} ({type(error).__name__})") from None


def _bounded_read(source: Any) -> bytes:
    """At most `MAX_RESPONSE_BYTES` of a response body, so a reply cannot exhaust memory."""
    try:
        return source.read(MAX_RESPONSE_BYTES)
    except (OSError, ValueError):  # pragma: no cover - a truncated or refused read
        return b""


class _Endpoint:
    """The two URLs, the token and the transport that `Transcriber` and `Player` share.

    The token is validated exactly as `BiflokClient` validates it — a value with whitespace or a
    control character cannot go into a header — kept in one attribute, put in exactly one
    `Authorization` header, and scrubbed out of every message this module raises (06 §6.5). Both
    URLs are resolved once here, so a URL Biflok may not be reached at fails when the transcriber
    or the player is built rather than on the first press.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: HttpTransport | None = None,
        timeout: float = SPEECH_TIMEOUT_SECONDS,
    ) -> None:
        # Raises BiflokError / TLSRequiredError for a URL Biflok may not be reached at (06 §6.5).
        self.transcribe_url = speech_url(base_url, TRANSCRIBE_PATH)
        self.speak_url = speech_url(base_url, SPEAK_PATH)
        try:
            self._token = validate_token(token)
        except SecretError as error:
            raise VoiceError(str(error)) from None
        self._transport: HttpTransport = https_transport if transport is None else transport
        self._timeout = float(timeout)

    def redact(self, text: str) -> str:
        """`text` with the token scrubbed out (06 §6.5)."""
        return redact(text, self._token)

    async def post(
        self,
        url: str,
        body: bytes,
        *,
        content_type: str,
        accept: str,
        failure: type[VoiceError],
    ) -> HttpResponse:
        """POST `body` to `url`; any transport failure becomes `failure`."""
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": content_type,
            "Accept": accept,
            "User-Agent": f"biflok-desktop-bee/{__version__}",
        }
        try:
            return await self._transport(
                "POST", url, headers=headers, body=body, timeout=self._timeout
            )
        except VoiceError as error:
            raise failure(self.redact(str(error))) from error
        except Exception as error:  # noqa: BLE001 - a transport of any shape may fail
            raise failure(
                self.redact(f"the request to Biflok failed ({type(error).__name__})")
            ) from None

    async def get(self, url: str, *, failure: type[VoiceError]) -> HttpResponse:
        """GET `url` for JSON; any transport failure becomes `failure`."""
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "User-Agent": f"biflok-desktop-bee/{__version__}",
        }
        try:
            return await self._transport(
                "GET", url, headers=headers, body=b"", timeout=self._timeout
            )
        except VoiceError as error:
            raise failure(self.redact(str(error))) from error
        except Exception as error:  # noqa: BLE001 - a transport of any shape may fail
            raise failure(
                self.redact(f"the request to Biflok failed ({type(error).__name__})")
            ) from None

    def refusal(self, response: HttpResponse, what: str) -> str:
        """One line about a refused request: its status and, if short, the server's reason.

        Only a JSON `detail`/`message`/`error` that is a plain string is repeated, cut to
        `REFUSAL_MAX_CHARS` and redacted: a validation error's structured detail can echo a
        request body, which is exactly the text 06 §6.5 keeps out of logs.
        """
        detail = ""
        if response.body:
            with contextlib.suppress(UnicodeDecodeError, json.JSONDecodeError, ValueError):
                payload = json.loads(response.body.decode("utf-8"))
                if isinstance(payload, dict):
                    for key in ("detail", "message", "error"):
                        value = payload.get(key)
                        if isinstance(value, str) and value.strip():
                            detail = value.strip()[:REFUSAL_MAX_CHARS]
                            break
        message = f"Biflok refused the {what} ({response.status})"
        return self.redact(f"{message}: {detail}" if detail else message)


@dataclass(frozen=True, slots=True)
class Transcript:
    """What Biflok heard: the words, and the language it was listening for (02)."""

    text: str
    language: str = ""


class Transcriber:
    """Turn a recording into text over `POST /v1/desktop/transcribe` (02, 04 §4.6).

    The WAV bytes go in the body with `Content-Type: audio/wav` — what the server's handler reads
    — and the answer is `{text, language}`. A refusal, a body that is not JSON, a missing `text`
    and an empty transcription are all `TranscribeError`: the caller shows one message and never
    parses a status code itself. Nothing here logs the words.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: HttpTransport | None = None,
        timeout: float = SPEECH_TIMEOUT_SECONDS,
    ) -> None:
        self._endpoint = _Endpoint(base_url, token, transport=transport, timeout=timeout)

    @property
    def url(self) -> str:
        """The endpoint this transcriber posts to (no token in it, 06 §6.5)."""
        return self._endpoint.transcribe_url

    async def transcribe(self, wav: bytes) -> Transcript:
        """Turn `wav` into text; `TranscribeError` when Biflok cannot or hears nothing."""
        if not wav:
            raise TranscribeError("there is no recording to transcribe")
        response = await self._endpoint.post(
            self._endpoint.transcribe_url,
            wav,
            content_type=WAV_CONTENT_TYPE,
            accept="application/json",
            failure=TranscribeError,
        )
        if not response.ok:
            raise TranscribeError(self._endpoint.refusal(response, "transcription"))
        payload = _json_object(response.body, "transcription", TranscribeError)
        text = payload.get("text")
        if not isinstance(text, str):
            raise TranscribeError("Biflok's transcription answer has no text")
        heard = text.strip()
        if not heard:
            raise TranscribeError("nothing was recognised in that recording")
        language = payload.get("language")
        return Transcript(heard, language.strip() if isinstance(language, str) else "")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Transcriber({self.url!r})"


class Player:
    """Speak a reply: fetch `/v1/desktop/speak` and hand the audio to a `Playback` (04 §4.6).

    One playback at a time: starting a reply stops whatever is still playing, and `stop()` — the
    STOP shortcut's other half — silences the player *and* drops a reply that is still being
    fetched, so a slow answer cannot start talking after the user asked for quiet. The reply text
    goes in the request body and nowhere else: no log line, no exception message.

    A `Player` with no `playback` is silent on purpose (a user who turned "speak replies" off, or a
    controller that has not wired Qt yet): `speak()` answers False without spending a TTS call.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        playback: Playback | None = None,
        transport: HttpTransport | None = None,
        timeout: float = SPEECH_TIMEOUT_SECONDS,
        voice: str = "",
    ) -> None:
        self._endpoint = _Endpoint(base_url, token, transport=transport, timeout=timeout)
        self._playback = playback
        self._voice = voice.strip()
        self._generation = 0

    @property
    def url(self) -> str:
        """The endpoint this player fetches from (no token in it, 06 §6.5)."""
        return self._endpoint.speak_url

    @property
    def playing(self) -> bool:
        """Whether a reply is being played right now."""
        return _playing(self._playback)

    @property
    def voice(self) -> str:
        """The TTS voice asked for; empty means the household's own."""
        return self._voice

    def set_voice(self, voice: str) -> None:
        """Change the voice for the next reply (the settings window's "voice" field)."""
        self._voice = voice.strip()

    def stop(self) -> None:
        """Silence the player and drop a reply that has not started yet (STOP)."""
        self._generation += 1
        playback = self._playback
        if playback is None:
            return
        try:
            playback.stop()
        except Exception as error:  # noqa: BLE001 - a transport must not break the stop path
            log.warning("voice: the player failed to stop (%s)", type(error).__name__)

    async def speak(self, text: str, *, voice: str | None = None) -> bool:
        """Fetch and play `text`; False when it was empty, superseded, or there is no player.

        `SpeakError` is raised when Biflok refuses the request or answers with no audio. A STOP
        that lands while the audio is still being fetched makes this return False and play nothing.
        """
        playback = self._playback
        if playback is None:
            log.debug("voice: replies are not spoken; no playback transport is configured")
            return False
        wanted = (text or "").strip()
        if not wanted:
            return False
        # One playback at a time: this stops the previous reply and invalidates its fetch.
        self.stop()
        generation = self._generation
        body: dict[str, str] = {"text": wanted}
        chosen = (self._voice if voice is None else voice).strip()
        if chosen:
            body["voice"] = chosen
        response = await self._endpoint.post(
            self._endpoint.speak_url,
            json.dumps(body).encode("utf-8"),
            content_type="application/json",
            accept="audio/*",
            failure=SpeakError,
        )
        if generation != self._generation:
            log.info("voice: a reply was dropped because playback was stopped")
            return False
        if not response.ok:
            raise SpeakError(self._endpoint.refusal(response, "spoken reply"))
        if not response.body:
            raise SpeakError("Biflok answered the spoken reply with no audio")
        try:
            playback.play(response.body)
        except Exception as error:  # noqa: BLE001 - a transport of any shape may fail
            raise SpeakError(f"the reply could not be played ({type(error).__name__})") from None
        log.info("voice: playing %s bytes of a reply", len(response.body))
        return True

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Player({self.url!r}, playing={self.playing})"


def _playing(playback: Playback | None) -> bool:
    """`playback.playing`, read leniently so a fake or a missing property is not an error."""
    if playback is None:
        return False
    try:
        return bool(getattr(playback, "playing", False))
    except Exception:  # noqa: BLE001 - a status read must never break the caller
        return False


def audio_hint(audio: bytes) -> str:
    """The file extension to hint `QMediaPlayer` with, from the bytes' magic number.

    The TTS backend decides the format (02), so the player sniffs it rather than trusting a
    header: RIFF/WAVE, MP3 (an `ID3` tag or a frame sync), Ogg and FLAC are recognised, and
    anything else is offered as a WAV, which is what the project's own backends return.
    """
    for magic, extension in AUDIO_HINTS:
        if audio.startswith(magic):
            return extension
    if len(audio) >= 2 and audio[0] == 0xFF and audio[1] & 0xE0 == 0xE0:
        return "mp3"
    return DEFAULT_AUDIO_HINT


class QtPlayback:
    """`QMediaPlayer` over an in-memory `QBuffer`: no temporary file, ever (06 §6.5).

    Qt is imported here, not at module import, so `voice.py` — and every test — loads without a
    multimedia backend. `player` and `output` may be injected, which is how the tests drive this
    class with a stand-in and never open an audio device or make a sound.
    """

    __slots__ = ("_buffer", "_device_type", "_open_mode", "_output", "_player", "_url")

    def __init__(self, player: Any | None = None, output: Any | None = None) -> None:
        try:
            from PySide6.QtCore import QBuffer, QIODevice, QUrl
        except ImportError as error:  # pragma: no cover - PySide6 is a project dependency
            raise PlaybackUnavailableError(
                f"playing a reply needs PySide6 QtCore ({type(error).__name__})"
            ) from None
        self._device_type = QBuffer
        self._open_mode = QIODevice.OpenModeFlag.ReadOnly
        self._url = QUrl
        self._buffer: Any | None = None
        if player is None:
            try:
                from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            except ImportError as error:
                raise PlaybackUnavailableError(
                    f"playing a reply needs PySide6 QtMultimedia ({type(error).__name__})"
                ) from None
            self._output = QAudioOutput()
            self._player = QMediaPlayer()
            self._player.setAudioOutput(self._output)
        else:
            self._player = player
            self._output = output
            if output is not None and hasattr(player, "setAudioOutput"):
                self._player.setAudioOutput(output)

    @property
    def player(self) -> Any:
        """The `QMediaPlayer` behind this transport, for the app to wire further if it wants."""
        return self._player

    @property
    def playing(self) -> bool:
        """Whether Qt reports the player as playing (the overlay can show a "speaking" chip)."""
        state = self._player.playbackState()
        return int(getattr(state, "value", state)) == QT_PLAYING_STATE

    def play(self, audio: bytes) -> None:
        """Play `audio` from memory, replacing whatever was playing."""
        self.stop()
        buffer = self._device_type()
        buffer.setData(audio)
        buffer.open(self._open_mode)
        self._buffer = buffer
        self._player.setSourceDevice(buffer, self._url(f"biflok-reply.{audio_hint(audio)}"))
        self._player.play()

    def stop(self) -> None:
        """Stop the player and close the buffer; safe when nothing is playing."""
        with contextlib.suppress(Exception):
            self._player.stop()
        buffer, self._buffer = self._buffer, None
        if buffer is not None:
            with contextlib.suppress(Exception):
                buffer.close()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"QtPlayback(playing={self.playing})"


# -- Push to talk ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Utterance:
    """One finished push-to-talk: what was heard, and what the caller should do with it.

    `send` is the "send immediately" setting (`config.send_immediately`, on by default): True
    means start a turn with `text`, False means put it in the input box and let the user edit.
    """

    text: str
    language: str = ""
    send: bool = True
    seconds: float = 0.0


class PushToTalk:
    """The talk key's two halves: press records, release transcribes (04 §4.6).

    `press()` is what `hotkey_activated` calls and `release()` what `hotkey_deactivated` awaits;
    `utterances` then carries one `Utterance` per press, and the controller decides — from
    `Utterance.send` — whether to send it as a turn or to fill the input box. A failed recording or
    transcription arrives on `errors` as one message, so nothing raises out of a Qt slot. `levels`
    forwards the recorder's 0.0–1.0 meter values.

    `stop()` is STOP: it drops the recording in progress and makes sure a transcription still in
    flight is thrown away instead of turning into a message the user no longer wants.
    """

    def __init__(
        self,
        recorder: Recorder,
        transcriber: Transcriber,
        *,
        send_immediately: bool = True,
    ) -> None:
        self._recorder = recorder
        self._transcriber = transcriber
        self._send = bool(send_immediately)
        self._generation = 0
        self.utterances: Signal[Utterance] = Signal("utterances")
        self.errors: Signal[str] = Signal("errors")
        self.levels: Signal[float] = Signal("levels")
        recorder.add_level_listener(self.levels.emit)
        recorder.add_stop_listener(self._on_stopped)

    # -- State -------------------------------------------------------------------------------

    @property
    def recording(self) -> bool:
        """Whether the talk key is being held right now."""
        return self._recorder.recording

    @property
    def send_immediately(self) -> bool:
        """Whether a finished utterance should be sent at once rather than edited first."""
        return self._send

    def set_send_immediately(self, send: bool) -> None:
        """Follow the setting: on sends the transcript as a turn, off fills the input box."""
        self._send = bool(send)

    @property
    def last_error(self) -> str | None:
        """The recorder's last failure, for a status line."""
        return self._recorder.last_error

    # -- The key -----------------------------------------------------------------------------

    def press(self) -> bool:
        """Start recording; False when there is no microphone (the reason goes to `errors`)."""
        if not self._recorder.start():
            self.errors.emit(self._recorder.last_error or "the microphone could not be opened")
            return False
        return True

    async def release(self) -> Utterance | None:
        """Stop recording, transcribe, and emit one `Utterance`; None when there is nothing.

        An empty recording is silence, not an error: a quick tap on the key says nothing. A failed
        transcription is reported on `errors` and does not raise, because the caller is a Qt slot,
        and a STOP during the request drops the transcript instead of sending it.
        """
        wav = self._recorder.finish()
        seconds = self._recorder.last_seconds
        if wav is None:
            return None
        generation = self._generation
        try:
            transcript = await self._transcriber.transcribe(wav)
        except VoiceError as error:
            if generation == self._generation:
                self.errors.emit(str(error))
            return None
        if generation != self._generation:
            log.info("voice: a transcript was dropped because STOP was pressed")
            return None
        utterance = Utterance(
            text=transcript.text,
            language=transcript.language,
            send=self._send,
            seconds=seconds,
        )
        log.info(
            "voice: %.2f s of audio became a transcript; %s",
            utterance.seconds,
            "sending it as a turn" if utterance.send else "filling the input box",
        )
        self.utterances.emit(utterance)
        return utterance

    def stop(self) -> None:
        """STOP: throw away the recording in progress and any transcript still in flight."""
        self._generation += 1
        self._recorder.cancel()

    def _on_stopped(self, reason: str) -> None:
        """A recorder stop reason; the cap is the one worth a line of its own."""
        if reason == STOP_FULL:
            log.info(
                "voice: the %g s cap ended the recording", self._recorder.max_seconds
            )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"PushToTalk(recording={self.recording}, send_immediately={self._send})"


def _json_object(body: bytes, what: str, error: type[VoiceError]) -> dict[str, Any]:
    """`body` as a JSON object, or `error` naming `what` — never the body itself."""
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise error(f"Biflok's {what} answer was not JSON") from None
    if not isinstance(payload, dict):
        raise error(f"Biflok's {what} answer was not a JSON object")
    return payload


__all__ = [
    "AUDIO_HINTS",
    "BLOCK_FRAMES",
    "CHANNELS",
    "DEFAULT_AUDIO_HINT",
    "FULL_SCALE",
    "JOIN_TIMEOUT_SECONDS",
    "MAX_RECORD_SECONDS",
    "MAX_RESPONSE_BYTES",
    "REFUSAL_MAX_CHARS",
    "SAMPLE_RATE",
    "SAMPLE_WIDTH",
    "SPEAK_PATH",
    "SPEECH_TIMEOUT_SECONDS",
    "STOP_FAILED",
    "STOP_FULL",
    "STOP_RELEASED",
    "TRANSCRIBE_PATH",
    "WAV_CONTENT_TYPE",
    "AudioBackend",
    "AudioStream",
    "AudioUnavailableError",
    "HttpResponse",
    "HttpTransport",
    "Playback",
    "PlaybackUnavailableError",
    "Player",
    "PushToTalk",
    "QtPlayback",
    "Recorder",
    "SoundDeviceBackend",
    "SpeakError",
    "TranscribeError",
    "Transcript",
    "Transcriber",
    "Utterance",
    "VoiceError",
    "audio_hint",
    "https_transport",
    "level_of",
    "speech_url",
    "wav_bytes",
]
