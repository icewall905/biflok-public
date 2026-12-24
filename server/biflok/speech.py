"""Talk to the speech backends the chat page speaks through.

Both backends offer the OpenAI audio API, so one client serves both: transcription
posts a WAV file and reads the text back, synthesis posts the text and reads the audio
back. `probe` is what the overview and the settings test ask before anything is spoken,
and it never raises: a backend that does not answer is a `down` probe, not an error.
"""

import asyncio
from datetime import datetime, timezone
import time
from typing import Any, TypedDict
from urllib.parse import urlsplit

import httpx

from .settings_store import (
    STT_DEFAULT_URL, TTS_DEFAULT_URL, SecretBox, SecretStorageUnavailable, SpeechSettings,
    read_speech, speech_from_value,
)

STT_LABEL = "Speech to text"
TTS_LABEL = "Text to speech"
# A probe is a status check, not a job: it gives up long before a person would.
PROBE_TIMEOUT = 3.0
TRANSCRIBE_TIMEOUT = 30.0
SPEAK_TIMEOUT = 30.0
# A voice backend that takes longer than this to answer is up but not comfortable to use.
SLOW_SECONDS = 1.5
MIME = {"mp3": "audio/mpeg", "wav": "audio/wav"}


class Probe(TypedDict):
    """One service's state, in the shape every probe in the console is reported in."""

    id: str
    label: str
    group: str
    state: str
    latency_ms: float | None
    detail: str | None
    checked_at: str


class SpeechError(Exception):
    """A speech backend did not answer, or answered with something this client cannot use."""


def _elapsed(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


def _host(url: str) -> str:
    return urlsplit(url).hostname or url


def _probe(identifier: str, label: str, state: str, detail: str | None, start: float) -> Probe:
    return {"id": identifier, "label": label, "group": "voice", "state": state,
            "latency_ms": _elapsed(start), "detail": detail,
            "checked_at": datetime.now(timezone.utc).isoformat()}


def _answered(answer: httpx.Response | None) -> list[dict]:
    """The voices one answer lists, or none when there is no answer or it cannot be read."""
    if answer is None or not answer.is_success:
        return []
    try:
        return voice_rows(answer.json())
    except ValueError:
        return []


def _rows(answer: Any, keys: tuple[str, ...]) -> list[Any]:
    """The list a backend wrapped in any of these keys, or the answer itself when it is one."""
    if isinstance(answer, list):
        return answer
    if not isinstance(answer, dict):
        return []
    for key in keys:
        found = answer.get(key)
        if isinstance(found, list):
            return found
    return []


def model_names(answer: Any) -> list[str]:
    """The model ids a `/v1/models` answer lists, in the order the backend listed them."""
    names: list[str] = []
    for row in _rows(answer, ("data", "models")):
        name = row if isinstance(row, str) else None
        if isinstance(row, dict):
            name = row.get("id") or row.get("name") or row.get("model")
        if isinstance(name, str) and name.strip() and name.strip() not in names:
            names.append(name.strip())
    return names


def voice_rows(answer: Any) -> list[dict]:
    """The voices a voice list names, each with its aliases, in the order it listed them."""
    voices: list[dict] = []
    for row in _rows(answer, ("voices", "data")):
        if isinstance(row, str):
            name, aliases = row, []
        elif isinstance(row, dict):
            name = row.get("name") or row.get("id") or row.get("voice")
            found = row.get("aliases")
            aliases = [alias for alias in found if isinstance(alias, str)] if isinstance(found, list) else []
        else:
            continue
        if isinstance(name, str) and name.strip():
            voices.append({"name": name.strip(), "aliases": aliases})
    return voices


class SpeechClient:
    """One pair of speech backends, as the console saved them.

    A test hands this client its own transport, so no backend is contacted; `box` is only
    needed when the settings arrive as the stored row rather than as a model.
    """

    def __init__(self, settings: SpeechSettings | dict, box: SecretBox | None = None, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        if isinstance(settings, SpeechSettings):
            self.settings = settings
        else:
            self.settings = speech_from_value(settings, box if box is not None else SecretBox(None))
        self.transport = transport
        self.stt_url = (self.settings.stt_url or STT_DEFAULT_URL).rstrip("/")
        self.tts_url = (self.settings.tts_url or TTS_DEFAULT_URL).rstrip("/")

    @property
    def api_key(self) -> str | None:
        secret = self.settings.api_key
        return secret.get_secret_value() if secret is not None else None

    def client(self, base_url: str, timeout: float) -> httpx.AsyncClient:
        """A client for one backend, with the saved key and this client's own transport."""
        key = self.api_key
        return httpx.AsyncClient(
            base_url=base_url, trust_env=False, transport=self.transport,
            headers={"Authorization": f"Bearer {key}"} if key else {},
            timeout=httpx.Timeout(timeout, connect=min(timeout, PROBE_TIMEOUT)),
        )

    async def models(self) -> list[str]:
        """The models the speech to text backend offers."""
        try:
            async with self.client(self.stt_url, PROBE_TIMEOUT) as client:
                answer = await client.get("/v1/models")
        except httpx.HTTPError:
            raise SpeechError("Could not reach the speech to text backend.") from None
        if not answer.is_success:
            raise SpeechError(f"The speech to text backend answered {answer.status_code} for its models.")
        try:
            return model_names(answer.json())
        except ValueError:
            raise SpeechError("The speech to text backend answered with something unreadable.") from None

    async def first_model(self) -> str:
        """The model to transcribe with when the console named none: the backend's first."""
        names = await self.models()
        if not names:
            raise SpeechError("The speech to text backend lists no models.")
        return names[0]

    async def transcribe(self, wav: bytes) -> tuple[str, float, str]:
        """Send one WAV file to be written out, and read back the text, its time and its model."""
        model = self.settings.stt_model or await self.first_model()
        form: dict[str, str] = {"model": model, "response_format": "json"}
        if self.settings.stt_language:
            form["language"] = self.settings.stt_language
        start = time.perf_counter()
        try:
            async with self.client(self.stt_url, TRANSCRIBE_TIMEOUT) as client:
                answer = await client.post("/v1/audio/transcriptions", data=form,
                                           files={"file": ("speech.wav", wav, "audio/wav")})
        except httpx.HTTPError:
            raise SpeechError("Could not reach the speech to text backend.") from None
        ms = _elapsed(start)
        if not answer.is_success:
            raise SpeechError(f"The speech to text backend answered {answer.status_code}.")
        try:
            body = answer.json()
        except ValueError:
            raise SpeechError("The speech to text backend answered with something unreadable.") from None
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str):
            raise SpeechError("The speech to text backend answered with no text.")
        return text.strip(), ms, model

    async def voices(self) -> dict:
        """The voices the text to speech backend offers, with the one this console speaks in."""
        try:
            async with self.client(self.tts_url, PROBE_TIMEOUT) as client:
                answer = await client.get("/v1/audio/voices")
        except httpx.HTTPError:
            raise SpeechError("Could not reach the text to speech backend.") from None
        if not answer.is_success:
            raise SpeechError(f"The text to speech backend answered {answer.status_code} for its voices.")
        try:
            rows = voice_rows(answer.json())
        except ValueError:
            raise SpeechError("The text to speech backend answered with something unreadable.") from None
        return {"default": self.settings.tts_voice, "voices": rows}

    async def speak(self, text: str, voice: str | None = None) -> tuple[bytes, str, float]:
        """Say one piece of text, and hand back its audio, its type and how long it took."""
        start = time.perf_counter()
        try:
            async with self.client(self.tts_url, SPEAK_TIMEOUT) as client:
                answer = await client.post("/v1/audio/speech", json={
                    "model": self.settings.tts_model,
                    "input": text,
                    "voice": voice or self.settings.tts_voice,
                    "response_format": self.settings.tts_format,
                })
        except httpx.HTTPError:
            raise SpeechError("Could not reach the text to speech backend.") from None
        ms = _elapsed(start)
        if not answer.is_success:
            raise SpeechError(f"The text to speech backend answered {answer.status_code}.")
        if not answer.content:
            raise SpeechError("The text to speech backend answered with no audio.")
        kind = answer.headers.get("content-type", "").split(";")[0].strip().lower()
        if not kind.startswith("audio/"):
            kind = MIME.get(self.settings.tts_format, "audio/mpeg")
        return answer.content, kind, ms

    async def probe(self) -> tuple[Probe, Probe]:
        """The state of both backends right now, as a speech to text and a text to speech probe."""
        stt, tts = await asyncio.gather(self.stt_probe(), self.tts_probe())
        return stt, tts

    async def stt_probe(self) -> Probe:
        """Health, then the model list: a backend that answers both is ready to transcribe."""
        start = time.perf_counter()
        try:
            async with self.client(self.stt_url, PROBE_TIMEOUT) as client:
                health = await client.get("/health")
                listing = await client.get("/v1/models") if health.is_success else None
        except httpx.HTTPError:
            return _probe("voice.stt", STT_LABEL, "down",
                          f"Could not reach {_host(self.stt_url)}.", start)
        if not health.is_success:
            detail = f"Answered {health.status_code} for its health check."
            return _probe("voice.stt", STT_LABEL, "down", detail, start)
        if listing is None or not listing.is_success:
            detail = f"Answered {listing.status_code} for its models." if listing is not None \
                else "Did not list its models."
            return _probe("voice.stt", STT_LABEL, "degraded", detail, start)
        try:
            names = model_names(listing.json())
        except ValueError:
            names = []
        if not names:
            return _probe("voice.stt", STT_LABEL, "degraded", "Lists no models.", start)
        detail = names[0] if len(names) == 1 else f"{names[0]} and {len(names) - 1} more"
        return _probe("voice.stt", STT_LABEL, "up", detail, start)

    async def tts_probe(self) -> Probe:
        """Health and the voice list: a backend with no voice, or a slow one, is degraded."""
        start = time.perf_counter()
        try:
            async with self.client(self.tts_url, PROBE_TIMEOUT) as client:
                health = await client.get("/health")
                listing = await client.get("/v1/audio/voices") if health.is_success else None
        except httpx.HTTPError:
            return _probe("voice.tts", TTS_LABEL, "down",
                          f"Could not reach {_host(self.tts_url)}.", start)
        elapsed = (time.perf_counter() - start)
        if not health.is_success:
            return _probe("voice.tts", TTS_LABEL, "down",
                          f"Answered {health.status_code} for its health check.", start)
        if listing is None or not listing.is_success:
            detail = f"Answered {listing.status_code} for its voices." if listing is not None \
                else "Did not list its voices."
            offered = _answered(health)
            if not offered:
                return _probe("voice.tts", TTS_LABEL, "degraded", detail, start)
        else:
            offered = _answered(listing)
            # The shim reports its voices in its health answer as well as in its catalogue,
            # so a catalogue it does not serve is not a backend with nothing to say.
            if not offered:
                offered = _answered(health)
            if not offered:
                return _probe("voice.tts", TTS_LABEL, "degraded", "Lists no voices.", start)
        state = "degraded" if elapsed > SLOW_SECONDS else "up"
        count = f"{len(offered)} voice" + ("" if len(offered) == 1 else "s")
        detail = count + (f", {elapsed:.1f} s to answer" if state == "degraded" else "")
        return _probe("voice.tts", TTS_LABEL, state, detail, start)


def _unreachable(detail: str) -> tuple[Probe, Probe]:
    """Both probes down with the same reason, for an app that cannot read its own settings."""
    return (_probe("voice.stt", STT_LABEL, "down", detail, time.perf_counter()),
            _probe("voice.tts", TTS_LABEL, "down", detail, time.perf_counter()))


async def probe(state) -> tuple[Probe, Probe]:
    """Both voice backends as the running app has them saved, for the overview's voice group.

    This is the entry point a probe group asks for: it answers even when the saved key cannot
    be opened, because a probe that raises would take its whole group down with it.
    """
    try:
        saved = await read_speech(state.db, state.secret_box)
    except SecretStorageUnavailable as error:
        return _unreachable(error.message)
    return await SpeechClient(saved, transport=getattr(state, "speech_transport", None)).probe()
