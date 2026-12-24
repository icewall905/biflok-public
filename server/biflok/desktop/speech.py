"""DB-10: the two speech routes the Desktop app uses, on the console's client and limiter.

02's "Speech" section gives the app the same two jobs the chat page has, over HTTPS and with
the same token that opens its WebSocket:

    POST /v1/desktop/transcribe   WAV (16 kHz mono, ≤ 60 s)  → {text, language}
    POST /v1/desktop/speak        {text, voice?}             → audio bytes

and one read the overlay needs to show the whole conversation, recognised voice turns included:

    GET  /v1/desktop/history      ?limit&before&since         → {messages, next_before}

Both authenticate the `Authorization: Bearer rtn_…` header exactly as `/v1/desktop` does — a
live token with `can_desktop` and a person to act as (03 §3.9) — and both then hand the work
to `speech_api`: the same saved backends (`speech_settings`), the same `SpeechClient`
(`client_for`), the same per-person rate limiter (`limiter`) and the same body, WAV and
`speech_calls` bookkeeping. Nothing here duplicates that logic, and the console's own routes
are untouched, so a household that never runs the app sees no change.

The limiter's key is the person the token is bound to, the identity a desktop session acts
as; the console keys its calls by the signed-in account. Both draw from the one
`CallLimiter` on the application's state, so a person signed in to the console and running
the app under the same name shares one budget, and the app cannot start a second one.

Wire it where `desktop/api.py` leaves room for it — one line, no edit to that file's routes:

    from . import speech as desktop_speech
    router.include_router(desktop_speech.router)
"""

from __future__ import annotations

import logging
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime
from sqlalchemy.exc import SQLAlchemyError

from .. import api_tokens, chat_history, speech, speech_api, speech_format
from . import settings as desktop_settings

LOGGER = logging.getLogger("biflok.desktop")

router = APIRouter()

#: One refusal for every way a token can be wrong: it never quotes the header (06 §6.5).
TOKEN_REFUSED = "Connect with a Desktop API token."
TOKEN_UNAVAILABLE = "Biflok could not check that token just now."
DISABLED = "The Desktop bee is switched off."
NOT_DESKTOP_WAV = "Send a 16 kHz mono WAV file, which is what the Desktop app records."

#: What `speech_calls.source` says about a call that came from the app rather than the console.
SOURCE = "desktop"

#: What the app records (02): one channel at 16 kHz. A file in another layout is refused
#: here rather than sent to a backend that would mis-read it as something it is not.
WAV_RATE = 16_000
WAV_CHANNELS = 1


def _unauthorised() -> HTTPException:
    """The one 401 both routes answer a token with, whenever it may not be used here."""
    return HTTPException(401, TOKEN_REFUSED, headers={"WWW-Authenticate": "Bearer"})


async def desktop_token(request: Request) -> dict:
    """The stored token behind the request, or the 401 that says it may not be used here.

    The same three conditions `/v1/desktop` refuses a socket for (02 "Auth"): the token is
    live, it carries `can_desktop`, and it is bound to a person. The header itself is never
    logged, echoed or answered with.
    """
    scheme, _, presented = request.headers.get("authorization", "").partition(" ")
    presented = presented.strip()
    if scheme.casefold() != "bearer" or not presented:
        raise _unauthorised()
    try:
        token = await api_tokens.resolve(request.app.state.db, presented)
    except SQLAlchemyError:
        LOGGER.warning("A desktop speech request could not check its token")
        raise HTTPException(503, TOKEN_UNAVAILABLE) from None
    if token is None or not token["can_desktop"] or not token["person_key"]:
        LOGGER.warning("A desktop speech request was refused: the token may not be used")
        raise _unauthorised()
    return token


#: A route's dependency: the token dict `api_tokens.resolve` returns, or a raised refusal.
DesktopToken = Annotated[dict, Depends(desktop_token)]


async def _check_enabled(state) -> None:
    """Refuse while the kill switch is off: `desktop.enabled` governs the whole feature."""
    try:
        settings = await desktop_settings.read(state.db)
    except SQLAlchemyError:
        raise HTTPException(503, TOKEN_UNAVAILABLE) from None
    if not settings.enabled:
        raise HTTPException(403, DISABLED)


def _recording(audio: bytes) -> float:
    """The length in seconds of the app's recording, or the refusal that says why not.

    The bounds are the console's own (`speech_api`), plus 02's layout: the app records one
    channel at 16 kHz, so nothing else is sent to a backend under that promise.
    """
    seconds = speech_api.wav_seconds(audio)
    if seconds is None:
        raise HTTPException(415, speech_api.NOT_WAV)
    if seconds > speech_api.MAX_SECONDS:
        raise HTTPException(413, speech_api.TOO_LONG)
    layout = speech_api.wav_layout(audio)
    if layout is None:
        raise HTTPException(415, speech_api.NOT_WAV)
    if layout != (WAV_RATE, WAV_CHANNELS):
        raise HTTPException(415, NOT_DESKTOP_WAV)
    return seconds


@router.post("/v1/desktop/transcribe")
async def transcribe(request: Request, token: DesktopToken) -> dict:
    """Write one WAV recording out as text, and say which language it was asked in."""
    state = request.app.state
    await _check_enabled(state)
    settings = await speech_api.speech_settings(state)
    if not speech_api.limiter(state).allow(token["person_key"]):
        raise HTTPException(429, speech_api.TOO_MANY)
    audio = await speech_api.read_audio(request)
    seconds = _recording(audio)
    audio_ms = round(seconds * 1000, 1)
    client = speech_api.client_for(state, settings)
    start = time.perf_counter()
    try:
        heard, ms, _model = await client.transcribe(audio)
    except speech.SpeechError as error:
        await speech_api.record(
            state, token["person_key"], "stt", speech_api.elapsed_ms(start), False, str(error),
            audio_ms=audio_ms, source=SOURCE,
        )
        raise HTTPException(503, str(error)) from None
    await speech_api.record(
        state, token["person_key"], "stt", ms, True, None, audio_ms=audio_ms, source=SOURCE,
    )
    return {"text": heard, "language": settings.stt_language}


@router.post("/v1/desktop/speak")
async def speak(data: speech_api.Say, request: Request, token: DesktopToken) -> Response:
    """Speak one reply in the household's voice, without the Markdown a voice would read out."""
    state = request.app.state
    await _check_enabled(state)
    settings = await speech_api.speech_settings(state)
    if not speech_api.limiter(state).allow(token["person_key"]):
        raise HTTPException(429, speech_api.TOO_MANY)
    readable = speech_format.plain(data.text).strip()
    if not readable:
        raise HTTPException(422, "There is nothing left to say once the formatting is gone.")
    client = speech_api.client_for(state, settings)
    start = time.perf_counter()
    try:
        audio, kind, ms = await client.speak(readable, data.voice)
    except speech.SpeechError as error:
        await speech_api.record(
            state, token["person_key"], "tts", speech_api.elapsed_ms(start), False, str(error),
            chars=len(readable), source=SOURCE,
        )
        raise HTTPException(503, str(error)) from None
    await speech_api.record(
        state, token["person_key"], "tts", ms, True, None, chars=len(readable), source=SOURCE,
    )
    return Response(audio, media_type=kind, headers={"X-Speech-Ms": f"{ms:.1f}"})


__all__ = ["DesktopToken", "desktop_token", "router", "transcribe", "speak"]


@router.get("/v1/desktop/history")
async def history(
    request: Request, token: DesktopToken,
    limit: Annotated[int, Query(ge=1, le=chat_history.MAX_LIMIT)] = chat_history.DEFAULT_LIMIT,
    before: Annotated[int | None, Query(ge=1)] = None,
    since: AwareDatetime | None = None,
) -> dict:
    """The token's person's own thread, so the app shows recognised voice turns too."""
    state = request.app.state
    await _check_enabled(state)
    return await chat_history.recent(state.db, token["person_key"], limit=limit, before=before,
                                     since=since)
