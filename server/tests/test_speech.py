"""The speech client: what it sends, what it reads back, and what it says when a backend is out.

Every request here goes through an ``httpx.MockTransport``, so neither stt.example nor
tts.example is contacted, and a passing test costs no network.
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
import unittest

import httpx
from cryptography.fernet import Fernet

from biflok import speech
from biflok.settings_store import SecretBox, SpeechSettings

STT = "https://stt.example"
TTS = "https://tts.example"
MODEL = "CohereLabs/cohere-transcribe-2.0-vllm"
KEY = "sentinel-speech-key"


class Services:
    """Both backends behind one transport, recording every request it answers."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.models = [{"id": MODEL}, {"id": "whisper-large"}]
        self.voices = [{"name": "jarvis", "aliases": ["j"]}, "omnivoice"]
        self.health_voices = ["jarvis"]
        self.text = "Hello there."
        self.audio = b"ID3 a small mp3"
        self.mime = "audio/mpeg"
        self.refuse: dict[str, int] = {}
        self.unreachable = False
        self.unreadable: set[str] = set()
        self.delay = 0.0

    def transport(self) -> httpx.MockTransport:
        async def handle(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.unreachable:
                raise httpx.ConnectError("no route to host", request=request)
            if request.url.path in self.refuse:
                return httpx.Response(self.refuse[request.url.path], text="refused")
            if request.url.path in self.unreadable:
                return httpx.Response(200, text="not json at all")
            if request.url.path == "/health":
                return httpx.Response(200, json={"status": "ok", "voices": self.health_voices})
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": self.models})
            if request.url.path == "/v1/audio/voices":
                return httpx.Response(200, json={"voices": self.voices})
            if request.url.path == "/v1/audio/transcriptions":
                return httpx.Response(200, json={"text": self.text})
            if request.url.path == "/v1/audio/speech":
                return httpx.Response(200, content=self.audio, headers={"content-type": self.mime})
            return httpx.Response(404, text="no such route")

        return httpx.MockTransport(handle)

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.calls]

    def body(self, path: str) -> httpx.Request:
        return next(request for request in self.calls if request.url.path == path)


def client(services: Services, **settings) -> speech.SpeechClient:
    saved = SpeechSettings(**{"stt_url": STT, "tts_url": TTS, **settings})
    return speech.SpeechClient(saved, transport=services.transport())


class TranscribeTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_recording_is_posted_with_its_model_and_language(self):
        services = Services()
        text, ms, model = await client(services, stt_model="cohere", api_key=KEY).transcribe(b"RIFFaudio")

        self.assertEqual((text, model), ("Hello there.", "cohere"))
        self.assertIsInstance(ms, float)
        body = services.body("/v1/audio/transcriptions")
        self.assertEqual(body.headers["authorization"], f"Bearer {KEY}")
        self.assertIn(b'name="file"', body.content)
        self.assertIn(b'filename="speech.wav"', body.content)
        self.assertIn(b'name="model"', body.content)
        self.assertIn(b"cohere", body.content)
        self.assertIn(b'name="language"', body.content)
        self.assertIn(b"en", body.content)
        self.assertIn(b'name="response_format"', body.content)

    async def test_an_unnamed_model_is_the_first_the_backend_lists(self):
        services = Services()
        heard, _, model = await client(services).transcribe(b"RIFFaudio")
        self.assertEqual(heard, "Hello there.")
        self.assertEqual(model, MODEL)
        self.assertEqual(services.paths[0], "/v1/models")
        self.assertIn(MODEL.encode(), services.body("/v1/audio/transcriptions").content)

    async def test_a_named_model_does_not_ask_for_the_list(self):
        services = Services()
        await client(services, stt_model="cohere").transcribe(b"RIFFaudio")
        self.assertEqual(services.paths, ["/v1/audio/transcriptions"])

    async def test_a_language_can_be_left_out(self):
        services = Services()
        await client(services, stt_model="cohere", stt_language=None).transcribe(b"RIFFaudio")
        self.assertNotIn(b'name="language"', services.body("/v1/audio/transcriptions").content)

    async def test_a_backend_that_refuses_is_a_speech_error(self):
        services = Services()
        services.refuse["/v1/audio/transcriptions"] = 500
        with self.assertRaises(speech.SpeechError) as raised:
            await client(services, stt_model="cohere").transcribe(b"RIFFaudio")
        self.assertIn("500", str(raised.exception))

    async def test_an_answer_with_no_text_is_a_speech_error(self):
        services = Services()
        services.unreadable.add("/v1/audio/transcriptions")
        with self.assertRaises(speech.SpeechError):
            await client(services, stt_model="cohere").transcribe(b"RIFFaudio")

    async def test_a_backend_that_is_not_there_is_a_speech_error(self):
        services = Services()
        services.unreachable = True
        with self.assertRaises(speech.SpeechError) as raised:
            await client(services, stt_model="cohere").transcribe(b"RIFFaudio")
        self.assertIn("Could not reach", str(raised.exception))


class SpeakTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_reply_is_posted_with_its_voice_and_format(self):
        services = Services()
        audio, kind, ms = await client(services, api_key=KEY).speak("Good evening.", "nova")
        self.assertEqual((audio, kind), (services.audio, "audio/mpeg"))
        self.assertIsInstance(ms, float)
        body = services.body("/v1/audio/speech")
        self.assertEqual(body.headers["authorization"], f"Bearer {KEY}")
        payload = httpx.Response(200, content=body.content).json()
        self.assertEqual(payload, {"model": "omnivoice", "input": "Good evening.", "voice": "nova",
                                   "response_format": "mp3"})

    async def test_the_saved_voice_is_used_when_the_caller_names_none(self):
        services = Services()
        await client(services, tts_voice="jarvis").speak("Hello.")
        payload = httpx.Response(200, content=services.body("/v1/audio/speech").content).json()
        self.assertEqual(payload["voice"], "jarvis")

    async def test_a_wav_setting_asks_for_wav(self):
        services = Services()
        services.audio, services.mime = b"RIFFwav", "audio/wav"
        audio, kind, _ = await client(services, tts_format="wav", tts_model="tts-1").speak("Hello.")
        self.assertEqual((audio, kind), (b"RIFFwav", "audio/wav"))
        payload = httpx.Response(200, content=services.body("/v1/audio/speech").content).json()
        self.assertEqual((payload["response_format"], payload["model"]), ("wav", "tts-1"))

    async def test_a_backend_that_sends_no_type_still_names_the_audio(self):
        def handle(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"mp3 bytes")

        client_without_type = speech.SpeechClient(
            SpeechSettings(stt_url=STT, tts_url=TTS), transport=httpx.MockTransport(handle))
        _, kind, _ = await client_without_type.speak("Hello.")
        self.assertEqual(kind, "audio/mpeg")

    async def test_an_empty_answer_is_a_speech_error(self):
        def handle(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"")

        empty = speech.SpeechClient(SpeechSettings(stt_url=STT, tts_url=TTS),
                                    transport=httpx.MockTransport(handle))
        with self.assertRaises(speech.SpeechError) as raised:
            await empty.speak("Hello.")
        self.assertIn("no audio", str(raised.exception))

    async def test_a_slow_backend_that_refuses_is_a_speech_error(self):
        services = Services()
        services.refuse["/v1/audio/speech"] = 503
        with self.assertRaises(speech.SpeechError) as raised:
            await client(services).speak("Hello.")
        self.assertIn("503", str(raised.exception))


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_voice_keeps_its_aliases(self):
        services = Services()
        offered = await client(services, tts_voice="jarvis").voices()
        self.assertEqual(offered["default"], "jarvis")
        self.assertEqual(offered["voices"], [{"name": "jarvis", "aliases": ["j"]},
                                             {"name": "omnivoice", "aliases": []}])

    async def test_a_refused_voice_list_is_a_speech_error(self):
        services = Services()
        services.refuse["/v1/audio/voices"] = 500
        with self.assertRaises(speech.SpeechError):
            await client(services).voices()


class ParsingTests(unittest.TestCase):
    def test_models_are_read_from_a_wrapped_or_a_bare_list(self):
        self.assertEqual(speech.model_names({"data": [{"id": "a"}, {"id": "b"}]}), ["a", "b"])
        self.assertEqual(speech.model_names([{"name": "a"}, "b"]), ["a", "b"])
        self.assertEqual(speech.model_names({"models": [{"model": "a"}]}), ["a"])
        self.assertEqual(speech.model_names(None), [])

    def test_voices_are_read_with_their_aliases(self):
        self.assertEqual(speech.voice_rows({"voices": ["a", {"id": "b", "aliases": ["c", 1]}]}),
                         [{"name": "a", "aliases": []}, {"name": "b", "aliases": ["c"]}])
        self.assertEqual(speech.voice_rows({"voices": [None, 3, ""]}), [])


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_healthy_pair_is_up_with_what_each_one_offers(self):
        services = Services()
        stt, tts = await client(services).probe()
        self.assertEqual((stt["state"], stt["detail"]), ("up", f"{MODEL} and 1 more"))
        self.assertEqual((tts["state"], tts["detail"]), ("up", "2 voices"))
        for probe in (stt, tts):
            self.assertEqual(probe["group"], "voice")
            self.assertIsInstance(probe["latency_ms"], float)
            datetime.fromisoformat(probe["checked_at"])
        self.assertEqual((stt["id"], stt["label"]), ("voice.stt", "Speech to text"))
        self.assertEqual((tts["id"], tts["label"]), ("voice.tts", "Text to speech"))

    async def test_an_unreachable_backend_is_down_and_does_not_raise(self):
        services = Services()
        services.unreachable = True
        stt, tts = await client(services).probe()
        self.assertEqual((stt["state"], tts["state"]), ("down", "down"))
        self.assertIn("Could not reach", stt["detail"])
        self.assertIn("stt.example", stt["detail"])
        self.assertIn("tts.example", tts["detail"])

    async def test_a_backend_that_refuses_its_health_check_is_down(self):
        services = Services()
        services.refuse["/health"] = 503
        stt, tts = await client(services).probe()
        self.assertEqual((stt["state"], tts["state"]), ("down", "down"))
        self.assertIn("503", stt["detail"])
        self.assertNotIn("/v1/models", services.paths)

    async def test_a_transcriber_with_no_model_is_degraded(self):
        services = Services()
        services.models = []
        stt, _ = await client(services).probe()
        self.assertEqual(stt["state"], "degraded")
        self.assertEqual(stt["detail"], "Lists no models.")

    async def test_a_speaker_with_no_voice_anywhere_is_degraded(self):
        services = Services()
        services.voices, services.health_voices = [], []
        _, tts = await client(services).probe()
        self.assertEqual(tts["state"], "degraded")
        self.assertEqual(tts["detail"], "Lists no voices.")

    async def test_a_voice_list_it_cannot_read_falls_back_to_the_health_answer(self):
        services = Services()
        services.unreadable.add("/v1/audio/voices")
        _, tts = await client(services).probe()
        self.assertEqual((tts["state"], tts["detail"]), ("up", "1 voice"))

    async def test_a_speaker_that_takes_too_long_to_answer_is_degraded(self):
        services = Services()
        services.delay = speech.SLOW_SECONDS + 0.1
        _, tts = await client(services).probe()
        self.assertEqual(tts["state"], "degraded")
        self.assertIn("to answer", tts["detail"])

    async def test_a_voice_list_is_read_from_the_health_answer_when_the_catalogue_is_missing(self):
        services = Services()
        services.refuse["/v1/audio/voices"] = 404
        _, tts = await client(services).probe()
        self.assertEqual((tts["state"], tts["detail"]), ("up", "1 voice"))

    async def test_a_model_list_it_cannot_read_is_degraded(self):
        services = Services()
        services.refuse["/v1/models"] = 500
        stt, _ = await client(services).probe()
        self.assertEqual(stt["state"], "degraded")
        self.assertIn("500", stt["detail"])


class ConstructionTests(unittest.TestCase):
    def test_the_contract_defaults_are_the_household_backends(self):
        saved = SpeechSettings()
        self.assertEqual((saved.stt_url, saved.tts_url), ("https://stt.example", "https://tts.example"))
        self.assertEqual((saved.tts_model, saved.tts_voice, saved.tts_format), ("omnivoice", "jarvis", "mp3"))

    def test_a_stored_row_is_read_through_the_box(self):
        box = SecretBox(Fernet.generate_key().decode())
        stored = {"stt_url": STT, "tts_url": TTS, "api_key": box.encrypt(KEY)}
        opened = speech.SpeechClient(stored, box)
        self.assertEqual(opened.api_key, KEY)
        self.assertEqual(opened.stt_url, STT)

    def test_a_saved_url_with_a_trailing_slash_is_trimmed(self):
        opened = speech.SpeechClient(SpeechSettings(stt_url=STT + "/", tts_url=TTS + "/"))
        self.assertEqual((opened.stt_url, opened.tts_url), (STT, TTS))


class Rows:
    """What the one settings statement of the group probe returns."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    def mappings(self) -> "Rows":
        return self

    def one_or_none(self) -> dict | None:
        return self.rows[0] if self.rows else None


class SettingsRow:
    """The settings table as the group probe reads it, without PostgreSQL behind it."""

    def __init__(self, value: dict | None) -> None:
        self.value = value

    def connect(self) -> "SettingsRow":
        return self

    async def __aenter__(self) -> "SettingsRow":
        return self

    async def __aexit__(self, *rest) -> bool:
        return False

    async def execute(self, statement, params=None) -> Rows:
        return Rows([{"value": self.value}] if self.value is not None else [])


class GroupProbeTests(unittest.IsolatedAsyncioTestCase):
    """The entry point the overview's voice group asks for: it never raises."""

    def state(self, value: dict | None, box: SecretBox, services: Services):
        return SimpleNamespace(db=SettingsRow(value), secret_box=box, speech_transport=services.transport())

    async def test_the_saved_backends_are_probed_as_two_voice_probes(self):
        box = SecretBox(Fernet.generate_key().decode())
        services = Services()
        state = self.state({"stt_url": STT, "tts_url": TTS, "api_key": box.encrypt(KEY)}, box, services)
        stt, tts = await speech.probe(state)
        self.assertEqual((stt["state"], tts["state"]), ("up", "up"))
        self.assertEqual((stt["group"], tts["group"]), ("voice", "voice"))
        self.assertIn("/v1/audio/voices", services.paths)
        self.assertEqual(services.calls[0].headers["authorization"], f"Bearer {KEY}")

    async def test_a_key_that_cannot_be_opened_is_two_down_probes(self):
        sealed = SecretBox(Fernet.generate_key().decode())
        services = Services()
        state = self.state({"api_key": sealed.encrypt(KEY)}, SecretBox(Fernet.generate_key().decode()),
                           services)
        stt, tts = await speech.probe(state)
        self.assertEqual((stt["state"], tts["state"]), ("down", "down"))
        self.assertIn("different BIFLOK_SECRET_KEY", stt["detail"])
        self.assertEqual(services.calls, [])

    async def test_an_unsaved_deployment_is_probed_at_the_defaults(self):
        services = Services()
        state = self.state(None, SecretBox(None), services)
        stt, tts = await speech.probe(state)
        self.assertEqual((stt["state"], tts["state"]), ("up", "up"))
        self.assertEqual({call.url.host for call in services.calls}, {"stt.example", "tts.example"})
