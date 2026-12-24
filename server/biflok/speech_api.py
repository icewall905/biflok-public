"""Console routes for speech: the backends an administrator saves, and the voice Chat uses.

The settings routes are the administrator's and mirror the Voice ID page: the key is sealed
by the deployment's box and never leaves this module. The `/me/speech` routes are for any
signed-in person, because the chat page transcribes what they say and speaks the reply; each
of them writes one `speech_calls` row whether it worked or not, which is what Monitoring and
Home count. Nothing here contacts a live backend in a test: the app is handed a transport as
``state.speech_transport``.
"""

from collections import deque
import logging
import time
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import speech, speech_format
from .admin import Admin, User
from .settings_store import (
    SpeechSettings, SpeechUpdate, SecretStorageUnavailable, public_speech, read_speech, save_speech,
)

logger = logging.getLogger("biflok.speech_api")

settings_router = APIRouter(prefix="/admin/api/settings/speech")
user_router = APIRouter(prefix="/admin/api/me/speech")
router = APIRouter()

# A recording the browser makes is a minute of 16 kHz mono PCM, which is well under this.
MAX_AUDIO_BYTES = 4 * 1024 * 1024
MAX_SECONDS = 60.0
MAX_CHARS = 2000
CALLS_PER_MINUTE = 30
CALL_SECONDS = 60.0
VOICE_CACHE_SECONDS = 600
WAV_HEADER = (b"RIFF", b"WAVE")
TOO_BIG = "That recording is larger than the 4 MB a speech request may carry."
NOT_WAV = "Send a 16 kHz mono WAV file, which is what the chat page records."
TOO_LONG = "That recording is longer than a minute."
TOO_MANY = f"That is more than {CALLS_PER_MINUTE} speech calls a minute. Wait a moment and try again."
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_CHARS)]
SpokenVoice = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Say(BaseModel):
    """What the chat page asks to be spoken: the reply's text, and optionally its voice."""

    model_config = ConfigDict(extra="forbid")

    text: Text
    voice: SpokenVoice | None = None


class CallLimiter:
    """How many speech calls each sign-in has made in the last minute.

    One Biflok process serves the console, so keeping this in memory is enough: a restart
    forgives the count, and no household has enough callers for the two to disagree.
    """

    def __init__(self, limit: int = CALLS_PER_MINUTE, seconds: float = CALL_SECONDS) -> None:
        self.limit = limit
        self.seconds = seconds
        self.calls: dict[str, deque[float]] = {}

    def allow(self, username: str) -> bool:
        now = time.monotonic()
        recent = self.calls.setdefault(username, deque())
        while recent and now - recent[0] > self.seconds:
            recent.popleft()
        if len(recent) >= self.limit:
            return False
        recent.append(now)
        return True


def limiter(state) -> CallLimiter:
    existing = getattr(state, "speech_call_limit", None)
    if existing is None:
        existing = CallLimiter()
        state.speech_call_limit = existing
    return existing


def client_for(state, settings: SpeechSettings) -> speech.SpeechClient:
    """A speech client for the saved backends, with a test's own transport."""
    return speech.SpeechClient(settings, transport=getattr(state, "speech_transport", None))


async def speech_settings(state) -> SpeechSettings:
    """The saved speech settings, or the 409 that says why nothing may be spoken."""
    try:
        stored = await read_speech(state.db, state.secret_box)
    except SecretStorageUnavailable as error:
        raise HTTPException(409, error.message) from None
    if not stored.enabled:
        raise HTTPException(409, "Speech is turned off in Settings.")
    return stored


async def read_audio(request: Request) -> bytes:
    """The request body, refused as soon as it is longer than a recording may be."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_AUDIO_BYTES:
            raise HTTPException(413, TOO_BIG)
        chunks.append(chunk)
    return b"".join(chunks)


def wav_seconds(audio: bytes) -> float | None:
    """How long a WAV file plays, read from its own header; None when it is not one."""
    if len(audio) < 44 or audio[:4] != WAV_HEADER[0] or audio[8:12] != WAV_HEADER[1]:
        return None
    offset, byte_rate, size = 12, None, None
    while offset + 8 <= len(audio):
        name = audio[offset:offset + 4]
        length = int.from_bytes(audio[offset + 4:offset + 8], "little")
        body = offset + 8
        if name == b"fmt " and length >= 16 and body + 16 <= len(audio):
            byte_rate = int.from_bytes(audio[body + 8:body + 12], "little")
        elif name == b"data":
            # A recorder that writes its sizes at the end leaves the length at 0 or at the
            # whole file's size; either way the bytes after the header are what plays.
            size = length if 0 < length <= len(audio) - body else len(audio) - body
        offset = body + length + (length & 1)
    if not byte_rate or size is None:
        return None
    return size / byte_rate


def wav_layout(audio: bytes) -> tuple[int, int] | None:
    """A WAV file's sample rate and channel count, read from its own `fmt ` chunk.

    None when the bytes are not a WAV file or carry no readable format chunk. Callers that
    need a particular layout — the Desktop app records one channel at 16 kHz (02) — compare
    the pair, so a stereo or 44.1 kHz file is refused before a backend mis-reads it.
    """
    if len(audio) < 44 or audio[:4] != WAV_HEADER[0] or audio[8:12] != WAV_HEADER[1]:
        return None
    offset = 12
    while offset + 8 <= len(audio):
        name = audio[offset:offset + 4]
        length = int.from_bytes(audio[offset + 4:offset + 8], "little")
        body = offset + 8
        if name == b"fmt " and length >= 16 and body + 16 <= len(audio):
            channels = int.from_bytes(audio[body + 2:body + 4], "little")
            rate = int.from_bytes(audio[body + 4:body + 8], "little")
            return rate, channels
        offset = body + length + (length & 1)
    return None


async def record(
    state, username: str, kind: str, ms: float, ok: bool, error: str | None, *,
    audio_ms: float | None = None, chars: int | None = None, source: str = "chat",
) -> None:
    """Write one speech call row; a store that will not take it must not fail the request.

    ``source`` says which surface made the call — the chat page by default, or the Desktop
    app through its own routes — so Monitoring can tell them apart without changing the
    row's meaning.
    """
    try:
        async with state.db.begin() as connection:
            await connection.execute(text("""
                INSERT INTO speech_calls (username, kind, ms, ok, error, audio_ms, chars, source)
                VALUES (:username, :kind, :ms, :ok, :error, :audio_ms, :chars, :source)
            """), {"username": username, "kind": kind, "ms": ms, "ok": ok,
                   "error": error[:500] if error else None, "audio_ms": audio_ms, "chars": chars,
                   "source": source})
    except SQLAlchemyError:
        logger.warning("Biflok could not record a speech call")


def elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


@settings_router.get("")
async def get_settings(request: Request, user: Admin) -> dict:
    """The saved backends, with the key only ever described as stored or absent."""
    return await public_speech(request.app.state.db)


@settings_router.put("")
async def put_settings(data: SpeechUpdate, request: Request, user: Admin) -> dict:
    """Save the backends; a field left out keeps its stored value and "" clears the key."""
    state = request.app.state
    try:
        saved = await save_speech(state.db, user["username"], data, state.secret_box)
    except SecretStorageUnavailable as error:
        raise HTTPException(409, error.message) from None
    logger.info("Speech settings saved by %s", user["username"])
    return saved


@settings_router.post("/test")
async def test_settings(request: Request, user: Admin) -> dict:
    """Ask both backends how they are, changing nothing and speaking nothing."""
    state = request.app.state
    try:
        stored = await read_speech(state.db, state.secret_box)
    except SecretStorageUnavailable as error:
        raise HTTPException(409, error.message) from None
    stt, tts = await client_for(state, stored).probe()
    logger.info("Speech backends tested by %s: %s, %s", user["username"], stt["state"], tts["state"])
    return {"stt": stt, "tts": tts}


def voice_cache(state) -> dict[str, tuple[float, dict]]:
    cache = getattr(state, "speech_voice_cache", None)
    if cache is None:
        cache = {}
        state.speech_voice_cache = cache
    return cache


async def voices_for(state, settings: SpeechSettings) -> dict:
    """The voices the backend offers, held for ten minutes because the list rarely moves."""
    client = client_for(state, settings)
    key = f"{client.tts_url}|{settings.tts_voice}"
    cache = voice_cache(state)
    now = time.monotonic()
    held = cache.get(key)
    if held is not None and held[0] > now:
        return held[1]
    try:
        offered = await client.voices()
    except speech.SpeechError as error:
        raise HTTPException(503, str(error)) from None
    cache[key] = (now + VOICE_CACHE_SECONDS, offered)
    return offered


@user_router.get("/voices")
async def get_voices(request: Request, user: User) -> dict:
    """The voices the chat page may pick, and the one this console speaks in by default."""
    state = request.app.state
    return await voices_for(state, await speech_settings(state))


@user_router.post("/transcribe")
async def transcribe(request: Request, user: User) -> dict:
    """Write one WAV recording out as text, and say which model read it."""
    state = request.app.state
    settings = await speech_settings(state)
    if not limiter(state).allow(user["username"]):
        raise HTTPException(429, TOO_MANY)
    audio = await read_audio(request)
    seconds = wav_seconds(audio)
    if seconds is None:
        raise HTTPException(415, NOT_WAV)
    if seconds > MAX_SECONDS:
        raise HTTPException(413, TOO_LONG)
    client = client_for(state, settings)
    start = time.perf_counter()
    try:
        heard, ms, model = await client.transcribe(audio)
    except speech.SpeechError as error:
        await record(state, user["username"], "stt", elapsed_ms(start), False, str(error),
                     audio_ms=round(seconds * 1000, 1))
        raise HTTPException(503, str(error)) from None
    await record(state, user["username"], "stt", ms, True, None, audio_ms=round(seconds * 1000, 1))
    return {"text": heard, "ms": ms, "model": model}


@user_router.post("/speak")
async def speak(data: Say, request: Request, user: User) -> Response:
    """Speak one reply, without the Markdown a voice would read out as punctuation."""
    state = request.app.state
    settings = await speech_settings(state)
    if not limiter(state).allow(user["username"]):
        raise HTTPException(429, TOO_MANY)
    readable = speech_format.plain(data.text).strip()
    if not readable:
        raise HTTPException(422, "There is nothing left to say once the formatting is gone.")
    client = client_for(state, settings)
    start = time.perf_counter()
    try:
        audio, kind, ms = await client.speak(readable, data.voice)
    except speech.SpeechError as error:
        await record(state, user["username"], "tts", elapsed_ms(start), False, str(error),
                     chars=len(readable))
        raise HTTPException(503, str(error)) from None
    await record(state, user["username"], "tts", ms, True, None, chars=len(readable))
    return Response(audio, media_type=kind, headers={"X-Speech-Ms": f"{ms:.1f}"})


router.include_router(settings_router)
router.include_router(user_router)
