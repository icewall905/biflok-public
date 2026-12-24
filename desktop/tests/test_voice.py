"""DB-22: voice, with no microphone, no speaker and no network beyond loopback (04 §4.6).

Every device is a fake here: `FakeBackend` opens a `FakeStream` that hands out known blocks and
then either runs out or repeats for ever, `FakePlayback` records what it was asked to play, and
`FakeTransport` stands in for HTTPS. A later section runs the same two requests against a real HTTP
server on 127.0.0.1, so the production transport (`urllib` on a worker thread) is exercised too.
The Qt glue is driven with a stand-in `QMediaPlayer`, so no test opens an audio device or makes a
sound.

The rules these tests pin (04 §4.6, 02 "Speech", 06 §6.5): 16 kHz mono 16-bit WAV, a 60 s hard cap,
level callbacks for the meter, audio in memory and never on disk, one playback at a time, STOP
silences playback and drops a transcript in flight, and neither audio bytes, transcript text, reply
text nor the token ever reaches a log line.
"""

from __future__ import annotations

import asyncio
import builtins
import io
import json
import logging
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from biflok_desktop_bee import voice
from biflok_desktop_bee.client import BiflokError, TLSRequiredError
from biflok_desktop_bee.voice import (
    MAX_RECORD_SECONDS,
    SAMPLE_RATE,
    SPEAK_PATH,
    STOP_FAILED,
    STOP_FULL,
    STOP_RELEASED,
    TRANSCRIBE_PATH,
    AudioUnavailableError,
    HttpResponse,
    Player,
    PushToTalk,
    QtPlayback,
    Recorder,
    SpeakError,
    TranscribeError,
    Transcriber,
    Utterance,
    VoiceError,
    audio_hint,
    level_of,
    speech_url,
    wav_bytes,
)

#: A distinctive token, so a leak into a log line or a message is unmistakable (06 §6.5).
TOKEN = "rtn_DB22-not-a-real-token-5a1c9f"

#: The words a transcript must never leak into a log or an exception message.
SECRET_TEXT = "the launch code is four four two"

#: Audio whose bytes must never leak either; distinctive at a glance in a repr or a hex dump.
SECRET_AUDIO = b"\xde\xad\xbe\xef" * 256

#: Two blocks of "known frames": what a recording must give back byte for byte.
BLOCK_A = b"\x01\x02" * 512
BLOCK_B = b"\x03\x04" * 512

#: Blocks whose RMS are exactly 0.5 and 0.0, for the meter.
LOUD = b"\x00\x40" * 1024
SILENT = b"\x00\x00" * 1024


# -- Fakes -----------------------------------------------------------------------------------


class StreamEnded(Exception):
    """The scripted audio ran out, which is how a device error reaches the recorder."""


class FakeStream:
    """One fake input stream: known blocks, then either the end or the same blocks again."""

    def __init__(
        self,
        blocks: list[bytes],
        *,
        repeat: bool = False,
        read_error: BaseException | None = None,
    ) -> None:
        self.blocks = list(blocks)
        self.repeat = repeat
        self.read_error = read_error
        self.reads = 0
        self.frames_requested: list[int] = []
        self.closed = False
        self._index = 0

    def read(self, frames: int) -> bytes:
        if self.read_error is not None:
            raise self.read_error
        if self.closed:
            raise StreamEnded("the stream was closed")
        self.reads += 1
        self.frames_requested.append(frames)
        if not self.blocks:
            raise StreamEnded("the scripted audio ran out")
        if not self.repeat:
            return self.blocks.pop(0)
        block = self.blocks[self._index % len(self.blocks)]
        self._index += 1
        return block

    def close(self) -> None:
        self.closed = True


class FakeBackend:
    """An `AudioBackend` that hands out `FakeStream`s and remembers how it was opened."""

    def __init__(
        self,
        *blocks: bytes,
        repeat: bool = False,
        open_error: BaseException | None = None,
        read_error: BaseException | None = None,
    ) -> None:
        self.blocks = list(blocks)
        self.repeat = repeat
        self.open_error = open_error
        self.read_error = read_error
        self.opened: list[dict] = []
        self.streams: list[FakeStream] = []

    def open(self, *, samplerate: int, channels: int, blocksize: int) -> FakeStream:
        self.opened.append(
            {"samplerate": samplerate, "channels": channels, "blocksize": blocksize}
        )
        if self.open_error is not None:
            raise self.open_error
        stream = FakeStream(self.blocks, repeat=self.repeat, read_error=self.read_error)
        self.streams.append(stream)
        return stream


class FakePlayback:
    """A `Playback` that records what it played and how often it was stopped."""

    def __init__(self) -> None:
        self.played: list[bytes] = []
        self.stops = 0
        self.fail_with: BaseException | None = None
        self._playing = False

    def play(self, audio: bytes) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.played.append(audio)
        self._playing = True

    def stop(self) -> None:
        self.stops += 1
        self._playing = False

    @property
    def playing(self) -> bool:
        return self._playing


class FakeTransport:
    """An `HttpTransport` that answers from a script and records every request it is given."""

    def __init__(self, *answers: HttpResponse | BaseException) -> None:
        self.answers = list(answers)
        self.calls: list[dict] = []
        #: When `gate` is set, a request arrives at `arrived` and waits, for STOP-in-flight tests.
        self.arrived = asyncio.Event()
        self.gate: asyncio.Event | None = None

    async def __call__(self, method, url, *, headers, body, timeout) -> HttpResponse:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
            }
        )
        self.arrived.set()
        if self.gate is not None:
            await self.gate.wait()
        answer = self.answers.pop(0) if self.answers else HttpResponse(200, b"{}")
        if isinstance(answer, BaseException):
            raise answer
        return answer


def wait_until(predicate, *, timeout: float = 5.0, interval: float = 0.002) -> bool:
    """Poll `predicate` until it is true or `timeout` passes; answer what it ended as."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def frames_of(audio: bytes) -> tuple[int, int, int, bytes]:
    """(channels, sample width, frame rate, frames) read back out of a WAV."""
    with wave.open(io.BytesIO(audio), "rb") as handle:
        return (
            handle.getnchannels(),
            handle.getsampwidth(),
            handle.getframerate(),
            handle.readframes(handle.getnframes()),
        )


def a_transcriber(transport=None) -> Transcriber:
    """A transcriber over `https://biflok.example` with a (fake) transport."""
    return Transcriber("https://biflok.example", TOKEN, transport=transport or FakeTransport())


def a_player(playback=None, transport=None, **kwargs) -> Player:
    """A player over `https://biflok.example` with a fake playback and transport."""
    return Player(
        "https://biflok.example",
        TOKEN,
        playback=playback if playback is not None else FakePlayback(),
        transport=transport or FakeTransport(),
        **kwargs,
    )


def a_recorder(*blocks: bytes, repeat: bool = True, **kwargs) -> Recorder:
    """A recorder over a fake that hands out `blocks` (silence for ever by default)."""
    return Recorder(FakeBackend(*(blocks or (SILENT,)), repeat=repeat, **kwargs))


def a_transcript(text: str = SECRET_TEXT, language: str | None = "en") -> HttpResponse:
    """A 200 from `/v1/desktop/transcribe`."""
    payload = {"text": text}
    if language is not None:
        payload["language"] = language
    return HttpResponse(200, json.dumps(payload).encode())


# -- The WAV and the meter -------------------------------------------------------------------


def test_the_wav_header_is_16_khz_mono_16_bit():
    audio = wav_bytes(BLOCK_A)
    # The raw header fields, not only wave's opinion of them: RIFF/WAVE, PCM, 16000 Hz, mono.
    assert audio[:4] == b"RIFF"
    assert audio[8:12] == b"WAVE"
    assert audio[12:16] == b"fmt "
    assert audio[20:22] == b"\x01\x00"  # format 1: PCM
    assert audio[22:24] == b"\x01\x00"  # one channel
    assert int.from_bytes(audio[24:28], "little") == SAMPLE_RATE
    assert int.from_bytes(audio[28:32], "little") == SAMPLE_RATE * 2  # byte rate
    assert int.from_bytes(audio[32:34], "little") == 2  # block align
    assert int.from_bytes(audio[34:36], "little") == 16  # bits per sample
    assert frames_of(audio)[:3] == (1, 2, 16_000)


def test_the_wav_holds_exactly_the_samples_it_was_given():
    audio = wav_bytes(BLOCK_A + BLOCK_B)
    assert frames_of(audio)[3] == BLOCK_A + BLOCK_B
    assert len(audio) == 44 + len(BLOCK_A) + len(BLOCK_B)


def test_the_level_is_the_rms_of_the_block():
    assert level_of(LOUD) == pytest.approx(0.5)
    assert level_of(SILENT) == 0.0
    assert level_of(b"\x00\x80" * 16) == 1.0  # -32768, full scale
    assert level_of(b"") == 0.0
    assert level_of(b"\x00") == 0.0  # half a sample is not a sample


# -- The recorder ----------------------------------------------------------------------------


def test_the_recorder_asks_the_microphone_for_16_khz_mono_16_bit():
    backend = FakeBackend()
    recorder = Recorder(backend)
    assert recorder.recording is False
    assert recorder.sample_rate == 16_000
    assert recorder.max_seconds == MAX_RECORD_SECONDS == 60.0
    assert recorder.start() is True
    recorder.finish()
    assert backend.opened == [
        {"samplerate": 16_000, "channels": 1, "blocksize": voice.BLOCK_FRAMES}
    ]


def test_known_frames_come_back_byte_for_byte():
    recorder = Recorder(FakeBackend(BLOCK_A, BLOCK_B))
    assert recorder.start() is True
    assert wait_until(lambda: not recorder.recording)
    audio = recorder.finish()
    assert audio is not None
    assert frames_of(audio)[:3] == (1, 2, 16_000)
    assert frames_of(audio)[3] == BLOCK_A + BLOCK_B
    assert recorder.last_seconds == pytest.approx(2 * 512 / 16_000)


def test_the_recording_stops_at_sixty_seconds():
    # `FakeStream` ignores the requested block size and always returns 1024 frames. That is a
    # deliberate violation of the backend contract: the cap has to be the recorder's own, so a
    # device that hands back more than it was asked for still cannot push past 60 s.
    backend = FakeBackend(SILENT, repeat=True)
    recorder = Recorder(backend)
    assert recorder.start() is True
    assert wait_until(lambda: recorder.full), "the recorder never reached its cap"
    assert wait_until(lambda: not recorder.recording)
    audio = recorder.finish()
    assert audio is not None
    assert recorder.full is True
    assert recorder.stop_reason == STOP_FULL
    assert recorder.last_seconds == MAX_RECORD_SECONDS
    assert frames_of(audio)[3] == b"\x00\x00" * 960_000  # exactly 60 s, not one frame more
    # The hard stop is in how much it ever asked for: the cap and nothing beyond it.
    assert sum(backend.streams[0].frames_requested) == 960_000


def test_a_release_stops_the_recording():
    backend = FakeBackend(SILENT, repeat=True)
    recorder = Recorder(backend)
    assert recorder.start() is True
    stream = backend.streams[0]
    assert wait_until(lambda: stream.reads > 1)
    audio = recorder.finish()
    assert recorder.recording is False
    assert recorder.stop_reason == STOP_RELEASED
    assert audio is not None and len(audio) > 44
    reads = stream.reads
    time.sleep(0.05)  # a stray read would land here
    assert stream.reads == reads, "the microphone was read after the release"


def test_pressing_twice_does_not_open_a_second_stream():
    backend = FakeBackend(SILENT, repeat=True)
    recorder = Recorder(backend)
    assert recorder.start() is True
    try:
        assert recorder.start() is False
        assert "already running" in (recorder.last_error or "")
        assert len(backend.opened) == 1
    finally:
        recorder.cancel()


def test_an_empty_recording_is_no_audio():
    recorder = Recorder(FakeBackend())  # the script is empty: one read and the stream ends
    assert recorder.start() is True
    assert wait_until(lambda: not recorder.recording)
    assert recorder.finish() is None
    assert recorder.last_seconds == 0.0


def test_a_microphone_that_cannot_open_is_reported_not_raised():
    backend = FakeBackend(open_error=AudioUnavailableError("no input device here"))
    recorder = Recorder(backend)
    assert recorder.start() is False
    assert recorder.recording is False
    assert recorder.last_error == "no input device here"


def test_a_successful_start_clears_the_last_error():
    class Flaky(FakeBackend):
        """A microphone that refuses once (a locked wallet, a busy device) and then works."""

        def __init__(self) -> None:
            super().__init__(SILENT, repeat=True)
            self.refuse = True

        def open(self, *, samplerate: int, channels: int, blocksize: int) -> FakeStream:
            if self.refuse:
                self.refuse = False
                raise AudioUnavailableError("the microphone was busy")
            return super().open(samplerate=samplerate, channels=channels, blocksize=blocksize)

    recorder = Recorder(Flaky())
    assert recorder.start() is False
    assert recorder.last_error == "the microphone was busy"
    assert recorder.start() is True
    try:
        assert recorder.last_error is None
    finally:
        recorder.cancel()


def test_a_device_failure_inside_the_recording_is_a_stop_reason():
    backend = FakeBackend(read_error=RuntimeError("device unplugged"))
    recorder = Recorder(backend)
    assert recorder.start() is True
    assert wait_until(lambda: not recorder.recording)
    assert recorder.stop_reason == STOP_FAILED
    assert "RuntimeError" in (recorder.last_error or "")
    assert recorder.finish() is None


def test_cancel_throws_the_recording_away():
    recorder = a_recorder(LOUD)
    assert recorder.start() is True
    recorder.cancel()
    assert recorder.recording is False
    assert recorder.finish() is None


def test_level_callbacks_follow_the_audio():
    recorder = a_recorder(LOUD, SILENT, LOUD, repeat=False)
    levels: list[float] = []
    recorder.add_level_listener(levels.append)
    assert recorder.start() is True
    assert wait_until(lambda: not recorder.recording)
    recorder.finish()
    assert levels == [pytest.approx(0.5), 0.0, pytest.approx(0.5)]


def test_a_level_listener_that_raises_does_not_stop_the_recording():
    recorder = a_recorder(LOUD, SILENT, repeat=False)

    def broken(_level: float) -> None:
        raise RuntimeError("the meter is broken")

    recorder.add_level_listener(broken)
    assert recorder.start() is True
    assert wait_until(lambda: not recorder.recording)
    audio = recorder.finish()
    assert audio is not None
    assert frames_of(audio)[3] == LOUD + SILENT


def test_the_stop_listener_hears_why_the_recording_ended():
    reasons: list[str] = []
    capped = a_recorder()
    capped.add_stop_listener(reasons.append)
    assert capped.start() is True
    assert wait_until(lambda: capped.full)
    assert wait_until(lambda: reasons)
    capped.finish()
    assert reasons == [STOP_FULL]

    released = a_recorder()
    released.add_stop_listener(reasons.append)
    assert released.start() is True
    released.finish()
    assert reasons == [STOP_FULL, STOP_RELEASED]


def test_the_recorder_refuses_a_cap_over_the_protocol_limit():
    with pytest.raises(ValueError, match="at most 60"):
        Recorder(FakeBackend(), max_seconds=61.0)
    with pytest.raises(ValueError, match="one channel"):
        Recorder(FakeBackend(), channels=2)


def test_no_file_is_written_while_recording(monkeypatch):
    writes: list[tuple[object, str]] = []
    real_open = builtins.open

    def tracking_open(file, mode="r", *args, **kwargs):
        if set(str(mode)) & set("wxa+"):
            writes.append((file, str(mode)))
        return real_open(file, mode, *args, **kwargs)

    recorder = Recorder(FakeBackend(BLOCK_A))
    with monkeypatch.context() as patch:
        patch.setattr(builtins, "open", tracking_open)
        assert recorder.start() is True
        assert wait_until(lambda: not recorder.recording)
        audio = recorder.finish()
    assert isinstance(audio, bytes)
    assert audio[:4] == b"RIFF"
    assert writes == []


# -- The two URLs ----------------------------------------------------------------------------


def test_the_speech_urls_are_the_https_version_of_the_socket_url():
    assert speech_url("https://biflok.example", TRANSCRIBE_PATH) == (
        "https://biflok.example/v1/desktop/transcribe"
    )
    assert speech_url("https://biflok.example/", SPEAK_PATH) == (
        "https://biflok.example/v1/desktop/speak"
    )
    assert speech_url("https://biflok.example/biflok", TRANSCRIBE_PATH) == (
        "https://biflok.example/biflok/v1/desktop/transcribe"
    )
    assert speech_url("http://localhost:8080", TRANSCRIBE_PATH) == (
        "http://localhost:8080/v1/desktop/transcribe"
    )


def test_a_plain_http_speech_url_is_refused_for_another_host():
    with pytest.raises(TLSRequiredError):
        speech_url("http://biflok.example", TRANSCRIBE_PATH)


def test_a_speech_url_may_not_carry_a_secret():
    with pytest.raises(BiflokError, match="query"):
        speech_url("https://biflok.example?token=abc", TRANSCRIBE_PATH)
    with pytest.raises(BiflokError, match="username or password"):
        speech_url("https://user:pass@biflok.example", TRANSCRIBE_PATH)


def test_a_route_without_a_leading_slash_is_refused():
    with pytest.raises(ValueError, match="slash"):
        speech_url("https://biflok.example", "v1/desktop/transcribe")


def test_the_module_owns_the_two_route_paths():
    assert TRANSCRIBE_PATH == "/v1/desktop/transcribe"
    assert SPEAK_PATH == "/v1/desktop/speak"


# -- The transcriber -------------------------------------------------------------------------


async def test_a_transcript_comes_back_as_text_and_language():
    transport = FakeTransport(a_transcript())
    hearer = a_transcriber(transport)
    transcript = await hearer.transcribe(wav_bytes(BLOCK_A))
    assert (transcript.text, transcript.language) == (SECRET_TEXT, "en")
    (request,) = transport.calls
    assert request["method"] == "POST"
    assert request["url"] == "https://biflok.example/v1/desktop/transcribe"
    assert request["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert request["headers"]["Content-Type"] == "audio/wav"
    assert request["body"] == wav_bytes(BLOCK_A)
    assert request["timeout"] == voice.SPEECH_TIMEOUT_SECONDS


async def test_a_transcript_without_a_language_is_still_a_transcript():
    transport = FakeTransport(a_transcript(language=None))
    transcript = await a_transcriber(transport).transcribe(wav_bytes(BLOCK_A))
    assert (transcript.text, transcript.language) == (SECRET_TEXT, "")


async def test_a_refused_transcription_is_a_voice_error_with_its_status():
    transport = FakeTransport(
        HttpResponse(401, b'{"detail": "Connect with a Desktop API token."}')
    )
    with pytest.raises(TranscribeError) as raised:
        await a_transcriber(transport).transcribe(wav_bytes(BLOCK_A))
    message = str(raised.value)
    assert "401" in message
    assert "Connect with a Desktop API token." in message
    assert TOKEN not in message


async def test_a_refusal_that_is_not_json_only_reports_the_status():
    transport = FakeTransport(HttpResponse(502, b"<html>bad gateway</html>"))
    with pytest.raises(TranscribeError) as raised:
        await a_transcriber(transport).transcribe(wav_bytes(BLOCK_A))
    message = str(raised.value)
    assert "502" in message
    assert "bad gateway" not in message


@pytest.mark.parametrize("body", [b"<html>", b"[]", b"\xff\xfe"])
async def test_an_answer_that_is_not_a_json_object_is_refused(body):
    transport = FakeTransport(HttpResponse(200, body))
    with pytest.raises(TranscribeError, match="answer was not"):
        await a_transcriber(transport).transcribe(wav_bytes(BLOCK_A))


async def test_an_answer_without_text_is_refused():
    transport = FakeTransport(HttpResponse(200, b'{"language": "en"}'))
    with pytest.raises(TranscribeError, match="no text"):
        await a_transcriber(transport).transcribe(wav_bytes(BLOCK_A))


async def test_an_empty_transcript_is_refused():
    transport = FakeTransport(HttpResponse(200, b'{"text": "   ", "language": "en"}'))
    with pytest.raises(TranscribeError, match="nothing was recognised"):
        await a_transcriber(transport).transcribe(wav_bytes(BLOCK_A))


async def test_an_empty_recording_is_not_sent():
    transport = FakeTransport()
    with pytest.raises(TranscribeError, match="no recording"):
        await a_transcriber(transport).transcribe(b"")
    assert transport.calls == []


async def test_a_transport_failure_is_a_voice_error_without_the_token():
    transport = FakeTransport(VoiceError(f"cannot reach Biflok for {TOKEN}"))
    with pytest.raises(TranscribeError) as raised:
        await a_transcriber(transport).transcribe(wav_bytes(BLOCK_A))
    assert "cannot reach Biflok" in str(raised.value)
    assert TOKEN not in str(raised.value)


async def test_a_transport_that_raises_its_own_error_is_wrapped():
    transport = FakeTransport(ConnectionResetError("peer went away"))
    with pytest.raises(TranscribeError, match="ConnectionResetError"):
        await a_transcriber(transport).transcribe(wav_bytes(BLOCK_A))


def test_a_token_a_header_cannot_carry_is_refused_when_the_transcriber_is_built():
    for bad in ("", "  ", "tok en", "tok\nen"):
        with pytest.raises(VoiceError) as raised:
            Transcriber("https://biflok.example", bad)
        assert "tok en" not in str(raised.value)
        assert "tok\nen" not in str(raised.value)


def test_the_transcriber_reports_its_url_without_the_token():
    hearer = a_transcriber()
    assert hearer.url == "https://biflok.example/v1/desktop/transcribe"
    assert TOKEN not in repr(hearer)


async def test_the_transcriber_takes_its_own_timeout():
    transport = FakeTransport(a_transcript())
    hearer = Transcriber("https://biflok.example", TOKEN, transport=transport, timeout=5.0)
    await hearer.transcribe(wav_bytes(BLOCK_A))
    (request,) = transport.calls
    assert request["timeout"] == 5.0  # not the module default


# -- The player ------------------------------------------------------------------------------


async def test_a_reply_is_fetched_and_played():
    playback = FakePlayback()
    transport = FakeTransport(HttpResponse(200, SECRET_AUDIO, "audio/wav"))
    speaker = a_player(playback, transport)
    assert await speaker.speak(SECRET_TEXT) is True
    (request,) = transport.calls
    assert request["method"] == "POST"
    assert request["url"] == "https://biflok.example/v1/desktop/speak"
    assert request["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert request["headers"]["Content-Type"] == "application/json"
    assert json.loads(request["body"]) == {"text": SECRET_TEXT}
    assert playback.played == [SECRET_AUDIO]


async def test_the_voice_is_only_sent_when_it_is_set():
    transport = FakeTransport(
        HttpResponse(200, SECRET_AUDIO), HttpResponse(200, SECRET_AUDIO), HttpResponse(200, b"x")
    )
    default = a_player(transport=transport)
    await default.speak("hello")
    assert json.loads(transport.calls[0]["body"]) == {"text": "hello"}

    chosen = a_player(transport=transport, voice="alloy")
    assert chosen.voice == "alloy"
    await chosen.speak("hello")
    assert json.loads(transport.calls[1]["body"]) == {"text": "hello", "voice": "alloy"}

    await chosen.speak("hello", voice="verse")
    assert json.loads(transport.calls[2]["body"]) == {"text": "hello", "voice": "verse"}


async def test_playback_starts_and_stops():
    playback = FakePlayback()
    speaker = a_player(playback, FakeTransport(HttpResponse(200, SECRET_AUDIO)))
    assert speaker.playing is False
    assert await speaker.speak(SECRET_TEXT) is True
    assert speaker.playing is True
    speaker.stop()
    assert speaker.playing is False
    assert playback.stops >= 1


async def test_stop_stops_playback_and_is_safe_twice():
    playback = FakePlayback()
    speaker = a_player(playback, FakeTransport(HttpResponse(200, SECRET_AUDIO)))
    await speaker.speak(SECRET_TEXT)
    speaker.stop()
    speaker.stop()  # STOP pressed twice must not raise
    assert playback.playing is False


async def test_stop_drops_a_reply_that_is_still_being_fetched():
    playback = FakePlayback()
    transport = FakeTransport(HttpResponse(200, SECRET_AUDIO))
    transport.gate = asyncio.Event()
    speaker = a_player(playback, transport)
    task = asyncio.create_task(speaker.speak(SECRET_TEXT))
    await transport.arrived.wait()
    speaker.stop()  # the STOP shortcut lands while the audio is still in flight
    transport.gate.set()
    assert await task is False
    assert playback.played == []


async def test_one_playback_at_a_time_stops_the_previous_reply():
    playback = FakePlayback()
    first, second = b"first reply", b"second reply"
    speaker = a_player(playback, FakeTransport(HttpResponse(200, first), HttpResponse(200, second)))
    assert await speaker.speak("one") is True
    assert await speaker.speak("two") is True
    assert playback.played == [first, second]
    assert playback.stops >= 1


async def test_a_refused_spoken_reply_is_a_voice_error():
    transport = FakeTransport(HttpResponse(503, b'{"detail": "The speech backend is down."}'))
    with pytest.raises(SpeakError) as raised:
        await a_player(transport=transport).speak(SECRET_TEXT)
    message = str(raised.value)
    assert "503" in message
    assert "speech backend is down" in message
    assert SECRET_TEXT not in message


async def test_a_reply_with_no_audio_is_an_error():
    with pytest.raises(SpeakError, match="no audio"):
        await a_player(transport=FakeTransport(HttpResponse(200, b""))).speak(SECRET_TEXT)


async def test_a_player_without_a_transport_does_not_fetch():
    transport = FakeTransport(HttpResponse(200, SECRET_AUDIO))
    speaker = Player("https://biflok.example", TOKEN, playback=None, transport=transport)
    assert await speaker.speak(SECRET_TEXT) is False
    assert transport.calls == []
    assert speaker.playing is False


async def test_an_empty_reply_is_not_spoken():
    transport = FakeTransport(HttpResponse(200, SECRET_AUDIO))
    speaker = a_player(transport=transport)
    assert await speaker.speak("   ") is False
    assert await speaker.speak("") is False
    assert transport.calls == []


async def test_a_playback_that_cannot_play_is_a_speak_error():
    playback = FakePlayback()
    playback.fail_with = RuntimeError("no audio device")
    with pytest.raises(SpeakError, match="RuntimeError"):
        await a_player(playback, FakeTransport(HttpResponse(200, SECRET_AUDIO))).speak("hello")


async def test_a_playback_that_cannot_stop_does_not_break_stop():
    class Stuck(FakePlayback):
        def stop(self) -> None:
            raise RuntimeError("the sink is gone")

    speaker = a_player(Stuck(), FakeTransport(HttpResponse(200, SECRET_AUDIO)))
    speaker.stop()  # must not raise: STOP is the one thing that always has to work


def test_a_voice_can_be_changed_for_the_next_reply():
    speaker = a_player()
    assert speaker.voice == ""
    speaker.set_voice("  alloy  ")
    assert speaker.voice == "alloy"


# -- The Qt glue, against a stand-in QMediaPlayer --------------------------------------------


class FakeMediaPlayer:
    """Just enough of `QMediaPlayer` for `QtPlayback`: a source, a state, play and stop."""

    def __init__(self) -> None:
        self.sources: list[tuple[object, object]] = []
        self.plays = 0
        self.stops = 0
        self.state = 0
        self.output = None

    def setAudioOutput(self, output) -> None:  # noqa: N802 - Qt's name
        self.output = output

    def setSourceDevice(self, device, url) -> None:  # noqa: N802 - Qt's name
        self.sources.append((device, url))

    def play(self) -> None:
        self.plays += 1
        self.state = voice.QT_PLAYING_STATE

    def stop(self) -> None:
        self.stops += 1
        self.state = 0

    def playbackState(self) -> int:  # noqa: N802 - Qt's name
        return self.state


def test_the_qt_playback_hands_qmediaplayer_an_in_memory_wav_and_stops_it():
    pytest.importorskip("PySide6.QtCore")
    from PySide6.QtCore import QBuffer

    qplayer = FakeMediaPlayer()
    transport = QtPlayback(player=qplayer)
    assert transport.playing is False

    transport.play(SECRET_AUDIO)
    ((device, url),) = qplayer.sources
    assert isinstance(device, QBuffer)
    assert device.isOpen() is True
    assert bytes(device.data()) == SECRET_AUDIO
    assert url.toString() == "biflok-reply.wav"  # the bytes carry a RIFF header
    assert qplayer.plays == 1
    assert qplayer.stops == 1  # one playback at a time: play stops whatever was there
    assert transport.playing is True

    transport.stop()
    assert qplayer.stops == 2
    assert device.isOpen() is False  # the buffer is closed, so the bytes are not held
    assert transport.playing is False


def test_the_qt_playback_replaces_the_previous_source():
    pytest.importorskip("PySide6.QtCore")
    qplayer = FakeMediaPlayer()
    transport = QtPlayback(player=qplayer)
    transport.play(b"OggS first")
    transport.play(b"ID3 second")
    assert [url.toString() for _, url in qplayer.sources] == [
        "biflok-reply.ogg",
        "biflok-reply.mp3",
    ]
    assert qplayer.plays == 2
    assert qplayer.stops == 2  # each play stops what was there before


def test_a_real_qmediaplayer_is_constructed_stopped_and_stops_cleanly():
    pytest.importorskip("PySide6.QtMultimedia")
    try:
        from biflok_desktop_bee.app import create_application
    except Exception as error:  # pragma: no cover - depends on the shell, see PROGRESS.md
        pytest.skip(f"PySide6 cannot load here ({error})")
    create_application(["biflok-desktop-bee-tests"])
    transport = QtPlayback()
    try:
        assert transport.playing is False  # constructing it must not start anything
        transport.stop()
        assert transport.playing is False
    finally:
        transport.stop()


def test_the_audio_hint_matches_the_bytes():
    assert audio_hint(b"RIFF....WAVE") == "wav"
    assert audio_hint(b"ID3\x04....") == "mp3"
    assert audio_hint(b"\xff\xfb\x90\x44") == "mp3"
    assert audio_hint(b"OggS....") == "ogg"
    assert audio_hint(b"fLaC....") == "flac"
    assert audio_hint(b"\x00\x01\x02") == "wav"  # unknown falls back to what our backends send


# -- Push to talk ----------------------------------------------------------------------------


async def test_press_records_release_transcribes_and_sends_immediately():
    transport = FakeTransport(a_transcript())
    talk = PushToTalk(a_recorder(), a_transcriber(transport))
    heard: list[Utterance] = []
    talk.utterances.connect(heard.append)

    assert talk.press() is True
    assert talk.recording is True
    utterance = await talk.release()

    assert talk.recording is False
    assert utterance is not None
    assert utterance.text == SECRET_TEXT
    assert utterance.language == "en"
    assert utterance.send is True  # "send immediately" is on by default
    assert utterance.seconds > 0
    assert heard == [utterance]
    assert transport.calls and transport.calls[0]["url"].endswith(TRANSCRIBE_PATH)


async def test_with_send_immediately_off_the_utterance_asks_for_the_input_box():
    transport = FakeTransport(a_transcript(), a_transcript())
    talk = PushToTalk(a_recorder(), a_transcriber(transport), send_immediately=False)
    assert talk.send_immediately is False
    assert talk.press() is True
    first = await talk.release()
    assert first is not None
    assert first.send is False

    talk.set_send_immediately(True)
    assert talk.send_immediately is True
    assert talk.press() is True
    second = await talk.release()
    assert second is not None
    assert second.send is True


async def test_a_failed_transcription_is_reported_on_the_errors_signal():
    transport = FakeTransport(VoiceError("cannot reach Biflok (TimeoutError)"))
    talk = PushToTalk(a_recorder(), a_transcriber(transport))
    errors: list[str] = []
    heard: list[Utterance] = []
    talk.errors.connect(errors.append)
    talk.utterances.connect(heard.append)

    assert talk.press() is True
    assert await talk.release() is None
    assert errors == ["cannot reach Biflok (TimeoutError)"]
    assert heard == []
    assert SECRET_TEXT not in errors[0]


async def test_stop_during_the_request_drops_the_transcript():
    transport = FakeTransport(a_transcript())
    transport.gate = asyncio.Event()
    talk = PushToTalk(a_recorder(), a_transcriber(transport))
    heard: list[Utterance] = []
    talk.utterances.connect(heard.append)

    assert talk.press() is True
    task = asyncio.create_task(talk.release())
    await transport.arrived.wait()
    talk.stop()  # STOP while the transcript is in flight
    transport.gate.set()
    assert await task is None
    assert heard == []


async def test_stop_during_a_recording_discards_it():
    transport = FakeTransport()
    talk = PushToTalk(a_recorder(), a_transcriber(transport))
    assert talk.press() is True
    talk.stop()
    assert talk.recording is False
    assert await talk.release() is None
    assert transport.calls == []


async def test_press_reports_a_missing_microphone_on_the_errors_signal():
    backend = FakeBackend(open_error=AudioUnavailableError("no microphone here"))
    talk = PushToTalk(Recorder(backend), a_transcriber())
    errors: list[str] = []
    talk.errors.connect(errors.append)
    assert talk.press() is False
    assert errors == ["no microphone here"]
    assert await talk.release() is None


def test_the_level_stream_is_exposed_on_the_push_to_talk_object():
    talk = PushToTalk(a_recorder(LOUD, SILENT, repeat=False), a_transcriber())
    levels: list[float] = []
    talk.levels.connect(levels.append)
    assert talk.press() is True
    assert wait_until(lambda: not talk.recording)
    talk.stop()
    assert levels == [pytest.approx(0.5), 0.0]


async def test_levels_are_delivered_on_the_event_loops_thread():
    # The reading thread must never touch a widget: with a loop running, the recorder's stop and
    # level listeners arrive as loop callbacks (04 §4.6), which is how the overlay's meter is fed.
    talk = PushToTalk(a_recorder(LOUD), a_transcriber())
    threads: list[str] = []
    talk.levels.connect(lambda _level: threads.append(threading.current_thread().name))
    talk.press()
    await asyncio.sleep(0.05)
    talk.stop()
    assert threads  # the meter heard the microphone
    assert set(threads) == {threading.current_thread().name}


async def test_an_empty_recording_produces_no_utterance():
    talk = PushToTalk(Recorder(FakeBackend()), a_transcriber())
    assert talk.press() is True
    assert wait_until(lambda: not talk.recording)
    assert await talk.release() is None


async def test_a_second_press_while_recording_reports_one_errors_message():
    talk = PushToTalk(a_recorder(), a_transcriber())
    errors: list[str] = []
    talk.errors.connect(errors.append)
    assert talk.press() is True
    try:
        assert talk.press() is False
        assert errors == ["a recording is already running"]
    finally:
        talk.stop()


# -- The log rule (06 §6.5) ------------------------------------------------------------------


async def test_no_audio_and_no_transcript_reaches_the_log(caplog):
    caplog.set_level(logging.DEBUG)
    transport = FakeTransport(a_transcript(), HttpResponse(200, SECRET_AUDIO, "audio/wav"))
    playback = FakePlayback()
    talk = PushToTalk(
        Recorder(FakeBackend(SECRET_AUDIO, repeat=True)), a_transcriber(transport)
    )
    speaker = a_player(playback, transport)

    assert talk.press() is True
    utterance = await talk.release()
    assert utterance is not None
    assert await speaker.speak(utterance.text) is True
    speaker.stop()
    assert playback.played == [SECRET_AUDIO]

    written = caplog.text
    assert written  # the cycle did log something, so this is not a vacuous pass
    assert SECRET_TEXT not in written
    assert SECRET_TEXT.encode().hex() not in written
    assert SECRET_AUDIO.hex() not in written
    assert repr(SECRET_AUDIO) not in written
    assert TOKEN not in written


async def test_a_refusal_body_never_reaches_the_log(caplog):
    caplog.set_level(logging.DEBUG)
    refusal = json.dumps({"detail": f"could not read {SECRET_TEXT}"}).encode()
    talk = PushToTalk(a_recorder(), a_transcriber(FakeTransport(HttpResponse(500, refusal))))
    errors: list[str] = []
    talk.errors.connect(errors.append)
    assert talk.press() is True
    assert await talk.release() is None
    assert errors  # one message for the UI
    assert SECRET_TEXT not in caplog.text
    assert TOKEN not in caplog.text


# -- A real HTTP server on loopback: the production transport --------------------------------


class _Answer:
    """What the fake Biflok answers one route with."""

    def __init__(self, status: int, body: bytes, content_type: str = "application/json"):
        self.status = status
        self.body = body
        self.content_type = content_type


class _Handler(BaseHTTPRequestHandler):
    """Record one request and answer it from the server's script."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802 - http.server's name
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.requests.append(
            {
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": body,
            }
        )
        answer = self.server.answers.get(self.path)
        if answer is None:  # pragma: no cover - the tests script the route they call
            answer = _Answer(404, b'{"detail": "no such route"}')
        self.send_response(answer.status)
        self.send_header("Content-Type", answer.content_type)
        self.send_header("Content-Length", str(len(answer.body)))
        self.end_headers()
        self.wfile.write(answer.body)

    def log_message(self, *_args: object) -> None:
        """Stay silent: a test's server must not write to stderr."""


class LocalBiflok:
    """A speech server on 127.0.0.1, scripted per path, for the production transport."""

    def __init__(self, **answers: _Answer) -> None:
        self.answers = dict(answers)
        self.requests: list[dict] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.answers = self.answers
        self._server.requests = self.requests
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> LocalBiflok:
        self._thread.start()
        return self

    def __exit__(self, *_exception: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(2.0)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"


async def test_a_transcription_against_a_local_fake_biflok():
    answer = _Answer(200, a_transcript().body)
    with LocalBiflok(**{TRANSCRIBE_PATH: answer}) as biflok:
        hearer = Transcriber(biflok.base_url, TOKEN)  # the real https_transport
        transcript = await hearer.transcribe(wav_bytes(BLOCK_A))
    assert (transcript.text, transcript.language) == (SECRET_TEXT, "en")
    (request,) = biflok.requests
    assert request["path"] == TRANSCRIBE_PATH
    assert request["headers"]["authorization"] == f"Bearer {TOKEN}"
    assert request["headers"]["content-type"] == "audio/wav"
    assert request["body"] == wav_bytes(BLOCK_A)


async def test_a_refusal_from_the_local_fake_biflok_is_a_transcribe_error():
    answer = _Answer(401, b'{"detail": "Connect with a Desktop API token."}')
    with LocalBiflok(**{TRANSCRIBE_PATH: answer}) as biflok:
        with pytest.raises(TranscribeError) as raised:
            await Transcriber(biflok.base_url, TOKEN).transcribe(wav_bytes(BLOCK_A))
    assert "401" in str(raised.value)
    assert "Connect with a Desktop API token." in str(raised.value)


async def test_a_spoken_reply_from_the_local_fake_biflok_is_played():
    reply = wav_bytes(BLOCK_B)
    answer = _Answer(200, reply, "audio/wav")
    playback = FakePlayback()
    with LocalBiflok(**{SPEAK_PATH: answer}) as biflok:
        speaker = Player(biflok.base_url, TOKEN, playback=playback)
        assert await speaker.speak(SECRET_TEXT) is True
    assert playback.played == [reply]
    (request,) = biflok.requests
    assert request["path"] == SPEAK_PATH
    assert json.loads(request["body"]) == {"text": SECRET_TEXT}
    assert request["headers"]["authorization"] == f"Bearer {TOKEN}"


async def test_the_real_transport_hands_back_the_body_and_its_type():
    answer = _Answer(200, b"x" * 1024, "application/octet-stream")
    with LocalBiflok(**{SPEAK_PATH: answer}) as biflok:
        response = await voice.https_transport(
            "POST", f"{biflok.base_url}{SPEAK_PATH}", headers={}, body=b"{}", timeout=5.0
        )
    assert response.status == 200
    assert response.body == b"x" * 1024
    assert response.content_type == "application/octet-stream"
    assert response.ok is True


async def test_a_speech_host_that_cannot_be_reached_is_a_voice_error():
    # Port 1 on loopback: nothing listens there, so the connection is refused at once.
    with pytest.raises(TranscribeError, match="cannot reach"):
        await Transcriber("http://127.0.0.1:1", TOKEN).transcribe(wav_bytes(BLOCK_A))


# -- Edges -----------------------------------------------------------------------------------


def test_a_block_with_half_a_sample_loses_only_that_half():
    # A device can hand back an odd length. The level of such a block is still defined, and the
    # recorder keeps the whole samples and drops the stray byte rather than cutting a sample in two.
    assert level_of(b"\x00\x40\x00") == pytest.approx(0.5)
    recorder = Recorder(FakeBackend(b"\x01\x02\x03"))
    assert recorder.start() is True
    assert wait_until(lambda: not recorder.recording)
    audio = recorder.finish()
    assert audio is not None
    assert frames_of(audio)[3] == b"\x01\x02"


def test_wav_bytes_keeps_the_sample_rate_it_is_given():
    audio = wav_bytes(BLOCK_A, sample_rate=8_000)
    assert frames_of(audio)[2] == 8_000  # tests only; the app always records at 16000
