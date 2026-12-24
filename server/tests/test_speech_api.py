"""The speech console API: the settings an administrator saves, and the voice any sign-in uses.

Every upstream call goes through an ``httpx.MockTransport`` handed to the app as
``state.speech_transport``, and the settings table and the ``speech_calls`` table are answered
by a fake engine that records every write, so no speech backend and no database is contacted.
One class reads the disposable database instead, because the summary and the retention job
are statements against the real table.
"""

import json
import os
import unittest
from datetime import datetime, timezone

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, speech_api, telemetry
from biflok.api import create_app
from biflok.db import database_url, prune_traces
from biflok.settings_store import SecretBox, SpeechSettings

STT = "https://stt.example"
TTS = "https://tts.example"
MODEL = "CohereLabs/cohere-transcribe-2.0-vllm"
# A key no response and no log line may ever carry.
KEY = "sentinel-speech-key"
NOW = datetime(2026, 12, 12, 8, 15, tzinfo=timezone.utc)


def wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    """A silent 16 kHz mono PCM16 WAV file, the shape the chat page records."""
    data = b"\x00\x00" * int(seconds * rate)
    return (b"RIFF" + (36 + len(data)).to_bytes(4, "little") + b"WAVE"
            + b"fmt " + (16).to_bytes(4, "little") + (1).to_bytes(2, "little")
            + (1).to_bytes(2, "little") + rate.to_bytes(4, "little")
            + (rate * 2).to_bytes(4, "little") + (2).to_bytes(2, "little")
            + (16).to_bytes(2, "little") + b"data" + len(data).to_bytes(4, "little") + data)


class Services:
    """Both backends behind one transport, recording every request it answers."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.text = "Hello there."
        self.audio = b"ID3 a small mp3"
        self.mime = "audio/mpeg"
        self.refuse: dict[str, int] = {}
        self.unreachable = False

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            if self.unreachable:
                raise httpx.ConnectError("no route to host", request=request)
            if request.url.path in self.refuse:
                return httpx.Response(self.refuse[request.url.path], text="refused")
            if request.url.path == "/health":
                return httpx.Response(200, json={"status": "ok"})
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": MODEL}]})
            if request.url.path == "/v1/audio/voices":
                return httpx.Response(200, json={"voices": [{"name": "jarvis", "aliases": ["j"]}]})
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


class Rows:
    """What a statement returned: mappings, or the one row a caller asks for."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    def mappings(self) -> "Rows":
        return self

    def one(self) -> dict:
        return self.rows[0]

    def one_or_none(self) -> dict | None:
        return self.rows[0] if self.rows else None

    def __iter__(self):
        return iter(self.rows)


class Session:
    """One transaction of the fake store."""

    def __init__(self, database: "Store") -> None:
        self.database = database

    async def __aenter__(self) -> "Session":
        return self

    async def __aexit__(self, *rest) -> bool:
        return False

    async def execute(self, statement, params=None) -> Rows:
        return self.database.result(" ".join(str(statement).split()), dict(params or {}))


class Store:
    """The settings table and the speech call log, without PostgreSQL behind them.

    Every statement this API sends has its own answer here and every write is kept, so a
    test can say what was stored without a database. A statement the fixture does not know
    fails loudly rather than promising something the API never asked for.
    """

    def __init__(self, *, speech: dict | None = None) -> None:
        self.settings: dict[str, dict] = {}
        if speech is not None:
            self.settings["speech"] = speech
        self.calls: list[dict] = []
        self.revisions: list[str] = []

    def connect(self) -> Session:
        return Session(self)

    def begin(self) -> Session:
        return Session(self)

    def result(self, sql: str, params: dict) -> Rows:
        if "INSERT INTO settings_revisions" in sql:
            self.revisions.append(params["section"])
            return Rows([])
        if "INSERT INTO settings" in sql:
            row = {"value": json.loads(params["value"]), "updated_at": NOW, "updated_by": params["author"]}
            self.settings[params["key"]] = row
            return Rows([row])
        if sql.startswith("SELECT value, updated_at, updated_by FROM settings"):
            stored = self.settings.get(params["key"])
            return Rows([stored] if stored is not None else [])
        if sql.startswith("SELECT value FROM settings"):
            stored = self.settings.get(params["key"])
            return Rows([{"value": stored["value"]}] if stored is not None else [])
        if "INSERT INTO speech_calls" in sql:
            self.calls.append(dict(params))
            return Rows([])
        raise AssertionError(f"The fixture does not know this statement: {sql}")


def stored_speech(box: SecretBox, **overrides) -> dict:
    value = {**SpeechSettings().model_dump(exclude={"api_key"}), "api_key": box.encrypt(KEY),
             **overrides}
    return {"value": value, "updated_at": NOW, "updated_by": "admin"}


class Console:
    """The API with a signed-in person, faked backends and a faked store."""

    def __init__(self, *, store: Store | None = None, role: str = "admin",
                 box: SecretBox | None = None) -> None:
        self.box = box if box is not None else SecretBox(Fernet.generate_key().decode())
        self.store = store if store is not None else Store(speech=stored_speech(self.box))
        self.services = Services()
        self.app = create_app()
        self.app.state.db = self.store
        self.app.state.secret_box = self.box
        self.app.state.speech_transport = self.services.transport()
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": "hugo", "role": role}

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://console.test")


SETTINGS_ROUTES = [
    ("GET", "/admin/api/settings/speech", None),
    ("PUT", "/admin/api/settings/speech", {"tts_voice": "nova"}),
    ("POST", "/admin/api/settings/speech/test", None),
]


class AuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_settings_are_an_administrators_and_the_voice_is_anybodys(self):
        console = Console(role="viewer")
        async with console.client() as api:
            for method, path, body in SETTINGS_ROUTES:
                answer = await api.request(method, path, json=body)
                self.assertEqual(answer.status_code, 403, f"{method} {path}")
                self.assertEqual(answer.json()["detail"], "Administrator access required")
            offered = await api.get("/admin/api/me/speech/voices")
            heard = await api.post("/admin/api/me/speech/transcribe", content=wav(0.5))
        self.assertEqual(offered.status_code, 200)
        self.assertEqual(heard.status_code, 200)
        self.assertEqual(console.services.paths, ["/v1/audio/voices", "/v1/models",
                                                  "/v1/audio/transcriptions"])


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_unsaved_console_shows_the_backends_the_household_uses(self):
        console = Console(store=Store())
        async with console.client() as api:
            answer = await api.get("/admin/api/settings/speech")
        self.assertEqual(answer.status_code, 200)
        view = answer.json()
        self.assertEqual(view["stt_url"], "https://stt.example")
        self.assertEqual(view["tts_url"], "https://tts.example")
        self.assertIsNone(view["stt_model"])
        self.assertEqual((view["stt_language"], view["tts_model"], view["tts_voice"]), ("en", "omnivoice", "jarvis"))
        self.assertEqual((view["tts_format"], view["enabled"]), ("mp3", True))
        self.assertEqual((view["has_api_key"], view["api_key"]), (False, None))
        self.assertEqual((view["updated_at"], view["updated_by"]), (None, None))

    async def test_the_view_names_the_backends_and_never_the_key(self):
        console = Console()
        async with console.client() as api:
            answer = await api.get("/admin/api/settings/speech")
        view = answer.json()
        self.assertEqual((view["stt_url"], view["tts_url"]), ("https://stt.example", "https://tts.example"))
        self.assertTrue(view["has_api_key"])
        self.assertEqual(view["api_key"], "********")
        self.assertEqual((view["updated_at"], view["updated_by"]), (NOW.isoformat(), "admin"))
        self.assertNotIn(KEY, answer.text)

    async def test_saving_keeps_the_stored_key_and_an_empty_one_clears_it(self):
        console = Console()
        async with console.client() as api:
            saved = await api.put("/admin/api/settings/speech", json={"tts_voice": "nova"})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual((saved.json()["tts_voice"], saved.json()["has_api_key"]), ("nova", True))
            stored = console.store.settings["speech"]["value"]
            self.assertEqual(console.box.decrypt(stored["api_key"]), KEY)
            self.assertEqual(stored["tts_voice"], "nova")
            cleared = await api.put("/admin/api/settings/speech", json={"api_key": ""})
            self.assertFalse(cleared.json()["has_api_key"])
            self.assertIsNone(console.store.settings["speech"]["value"]["api_key"])
            self.assertEqual(console.store.settings["speech"]["value"]["tts_voice"], "nova")
        self.assertEqual(console.store.revisions, ["speech", "speech"])

    async def test_a_new_key_is_sealed_and_never_stored_as_typed(self):
        console = Console()
        async with console.client() as api:
            saved = await api.put("/admin/api/settings/speech", json={"api_key": "another-key"})
        self.assertTrue(saved.json()["has_api_key"])
        self.assertNotIn("another-key", json.dumps(console.store.settings["speech"]["value"]))
        self.assertEqual(console.box.decrypt(console.store.settings["speech"]["value"]["api_key"]),
                         "another-key")

    async def test_the_mask_posted_back_unchanged_keeps_the_stored_key(self):
        console = Console()
        saved_fields = ("stt_url", "stt_model", "stt_language", "tts_url", "tts_model",
                        "tts_voice", "tts_format", "enabled")
        async with console.client() as api:
            view = (await api.get("/admin/api/settings/speech")).json()
            saved = await api.put("/admin/api/settings/speech", json={
                **{field: view[field] for field in saved_fields}, "tts_voice": "nova",
                "api_key": view["api_key"]})
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.json()["has_api_key"])
        self.assertEqual(console.box.decrypt(console.store.settings["speech"]["value"]["api_key"]), KEY)

    async def test_a_blank_model_means_the_backend_picks_one(self):
        console = Console()
        async with console.client() as api:
            named = await api.put("/admin/api/settings/speech", json={"stt_model": "cohere"})
            self.assertEqual(named.json()["stt_model"], "cohere")
            blanked = await api.put("/admin/api/settings/speech", json={"stt_model": None})
            self.assertIsNone(blanked.json()["stt_model"])
            await api.put("/admin/api/settings/speech", json={"stt_model": "cohere"})
            spaced = await api.put("/admin/api/settings/speech", json={"stt_model": "   "})
            self.assertIsNone(spaced.json()["stt_model"])

    async def test_a_field_left_out_keeps_what_is_stored(self):
        console = Console(store=Store(speech=stored_speech(
            SecretBox(Fernet.generate_key().decode()), enabled=False, tts_format="wav",
            stt_language="de")))
        async with console.client() as api:
            saved = await api.put("/admin/api/settings/speech", json={"tts_voice": "nova"})
        view = saved.json()
        self.assertEqual((view["enabled"], view["tts_format"], view["stt_language"]),
                         (False, "wav", "de"))
        self.assertEqual(view["tts_voice"], "nova")

    async def test_saving_refuses_what_is_not_a_speech_setting(self):
        console = Console()
        async with console.client() as api:
            for body in ({"stt_url": "ftp://stt"}, {"stt_url": "http://user:secret@host"},
                         {"tts_format": "ogg"}, {"api_key": "x" * 4097}, {"unexpected": 1}):
                answer = await api.put("/admin/api/settings/speech", json=body)
                self.assertEqual(answer.status_code, 422, body)
                self.assertNotIn("secret@host", answer.text)

    async def test_a_key_that_cannot_be_sealed_is_a_conflict(self):
        console = Console(store=Store())
        console.app.state.secret_box = SecretBox(None)
        async with console.client() as api:
            answer = await api.put("/admin/api/settings/speech", json={"api_key": "a-new-key"})
        self.assertEqual(answer.status_code, 409)
        self.assertIn("BIFLOK_SECRET_KEY", answer.json()["detail"])
        self.assertNotIn("a-new-key", answer.text)


class TestRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_test_button_asks_both_backends(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/settings/speech/test")
        self.assertEqual(answer.status_code, 200)
        view = answer.json()
        self.assertEqual((view["stt"]["state"], view["tts"]["state"]), ("up", "up"))
        self.assertEqual((view["stt"]["id"], view["tts"]["id"]), ("voice.stt", "voice.tts"))
        self.assertEqual(console.services.paths.count("/health"), 2)

    async def test_a_backend_that_is_not_there_is_down_and_the_other_still_answers(self):
        console = Console()
        console.services.unreachable = True
        async with console.client() as api:
            view = (await api.post("/admin/api/settings/speech/test")).json()
        self.assertEqual((view["stt"]["state"], view["tts"]["state"]), ("down", "down"))
        self.assertIn("Could not reach", view["stt"]["detail"])

    async def test_an_unreadable_key_is_a_conflict_rather_than_a_probe(self):
        console = Console(store=Store(speech=stored_speech(SecretBox(Fernet.generate_key().decode()))))
        async with console.client() as api:
            answer = await api.post("/admin/api/settings/speech/test")
        self.assertEqual(answer.status_code, 409)
        self.assertIn("different BIFLOK_SECRET_KEY", answer.json()["detail"])
        self.assertEqual(console.services.calls, [])


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_voices_are_listed_with_their_aliases_and_held_for_ten_minutes(self):
        console = Console()
        async with console.client() as api:
            first = await api.get("/admin/api/me/speech/voices")
            second = await api.get("/admin/api/me/speech/voices")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), {"default": "jarvis",
                                        "voices": [{"name": "jarvis", "aliases": ["j"]}]})
        self.assertEqual(first.json(), second.json())
        self.assertEqual(console.services.paths.count("/v1/audio/voices"), 1)

    async def test_a_backend_that_refuses_its_voice_list_is_503(self):
        console = Console()
        console.services.refuse["/v1/audio/voices"] = 500
        async with console.client() as api:
            answer = await api.get("/admin/api/me/speech/voices")
        self.assertEqual(answer.status_code, 503)
        self.assertIn("500", answer.json()["detail"])

    async def test_a_turned_off_backend_is_a_conflict_the_page_hides_its_voice_for(self):
        box = SecretBox(Fernet.generate_key().decode())
        console = Console(box=box, store=Store(speech=stored_speech(box, enabled=False)))
        async with console.client() as api:
            answer = await api.get("/admin/api/me/speech/voices")
        self.assertEqual(answer.status_code, 409)
        self.assertEqual(console.services.calls, [])


class TranscribeTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_recording_comes_back_as_text_and_is_counted(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/transcribe", content=wav(1.0),
                                    headers={"content-type": "audio/wav"})
        self.assertEqual(answer.status_code, 200)
        view = answer.json()
        self.assertEqual(view["text"], "Hello there.")
        self.assertEqual(view["model"], MODEL)
        self.assertGreater(view["ms"], 0)
        sent = console.services.body("/v1/audio/transcriptions")
        self.assertIn(b'name="file"', sent.content)
        self.assertIn(b'name="language"', sent.content)
        row = console.store.calls[-1]
        self.assertEqual((row["kind"], row["ok"], row["username"], row["source"]),
                         ("stt", True, "hugo", "chat"))
        self.assertAlmostEqual(row["audio_ms"], 1000.0, delta=5)

    async def test_the_saved_model_is_asked_for_rather_than_the_first(self):
        box = SecretBox(Fernet.generate_key().decode())
        console = Console(box=box, store=Store(speech=stored_speech(box, stt_model="cohere")))
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/transcribe", content=wav(0.5))
        self.assertEqual(answer.json()["model"], "cohere")
        self.assertEqual(console.services.paths, ["/v1/audio/transcriptions"])
        self.assertIn(b"cohere", console.services.body("/v1/audio/transcriptions").content)

    async def test_a_backend_that_fails_is_503_and_still_counted(self):
        console = Console()
        console.services.refuse["/v1/audio/transcriptions"] = 500
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/transcribe", content=wav(0.5))
        self.assertEqual(answer.status_code, 503)
        self.assertIn("500", answer.json()["detail"])
        row = console.store.calls[-1]
        self.assertEqual((row["kind"], row["ok"]), ("stt", False))
        self.assertIn("500", row["error"])
        self.assertGreater(row["ms"], 0)

    async def test_a_recording_larger_than_a_request_is_refused_before_the_backend(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/transcribe",
                                    content=b"\x00" * (speech_api.MAX_AUDIO_BYTES + 1))
        self.assertEqual(answer.status_code, 413)
        self.assertEqual(answer.json()["detail"], speech_api.TOO_BIG)
        self.assertEqual(console.services.calls, [])
        self.assertEqual(console.store.calls, [])

    async def test_something_that_is_not_a_wav_is_refused_before_the_backend(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/transcribe", content=b"not a wav at all")
        self.assertEqual(answer.status_code, 415)
        self.assertEqual(answer.json()["detail"], speech_api.NOT_WAV)
        self.assertEqual(console.services.calls, [])

    async def test_a_recording_longer_than_a_minute_is_refused_before_the_backend(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/transcribe", content=wav(61))
        self.assertEqual(answer.status_code, 413)
        self.assertEqual(answer.json()["detail"], speech_api.TOO_LONG)
        self.assertEqual(console.services.calls, [])

    async def test_a_turned_off_backend_is_a_conflict(self):
        box = SecretBox(Fernet.generate_key().decode())
        console = Console(box=box, store=Store(speech=stored_speech(box, enabled=False)))
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/transcribe", content=wav(0.5))
        self.assertEqual(answer.status_code, 409)
        self.assertIn("turned off", answer.json()["detail"])
        self.assertEqual(console.services.calls, [])

    async def test_more_than_thirty_calls_a_minute_is_refused(self):
        console = Console()
        async with console.client() as api:
            for _ in range(speech_api.CALLS_PER_MINUTE):
                answer = await api.post("/admin/api/me/speech/transcribe", content=wav(0.1))
                self.assertEqual(answer.status_code, 200)
            refused = await api.post("/admin/api/me/speech/transcribe", content=wav(0.1))
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(refused.json()["detail"], speech_api.TOO_MANY)
        self.assertEqual(console.services.paths.count("/v1/audio/transcriptions"),
                         speech_api.CALLS_PER_MINUTE)


class SpeakTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_reply_is_spoken_and_its_markdown_dropped(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/speak", json={
                "text": "**Good evening.**\n\n- The kitchen is 21 degrees.\n- The door is locked."})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.headers["content-type"], "audio/mpeg")
        self.assertIn("x-speech-ms", {name.lower() for name in answer.headers})
        self.assertEqual(answer.content, console.services.audio)
        sent = json.loads(console.services.body("/v1/audio/speech").content)
        self.assertNotIn("**", sent["input"])
        self.assertNotIn("- ", sent["input"])
        self.assertIn("Good evening.", sent["input"])
        self.assertEqual((sent["voice"], sent["response_format"]), ("jarvis", "mp3"))
        row = console.store.calls[-1]
        self.assertEqual((row["kind"], row["ok"], row["chars"]), ("tts", True, len(sent["input"])))
        self.assertGreater(row["ms"], 0)

    async def test_a_chosen_voice_is_the_one_asked_for(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/speak", json={"text": "Hello.", "voice": "nova"})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(json.loads(console.services.body("/v1/audio/speech").content)["voice"], "nova")

    async def test_a_wav_setting_answers_with_wav(self):
        box = SecretBox(Fernet.generate_key().decode())
        console = Console(box=box, store=Store(speech=stored_speech(box, tts_format="wav")))
        console.services.mime = "audio/wav"
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/speak", json={"text": "Hello."})
        self.assertEqual(answer.headers["content-type"], "audio/wav")

    async def test_a_backend_that_fails_is_503_and_still_counted(self):
        console = Console()
        console.services.refuse["/v1/audio/speech"] = 503
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/speak", json={"text": "Hello."})
        self.assertEqual(answer.status_code, 503)
        self.assertIn("503", answer.json()["detail"])
        row = console.store.calls[-1]
        self.assertEqual((row["kind"], row["ok"]), ("tts", False))

    async def test_a_turned_off_backend_is_a_conflict(self):
        box = SecretBox(Fernet.generate_key().decode())
        console = Console(box=box, store=Store(speech=stored_speech(box, enabled=False)))
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/speak", json={"text": "Hello."})
        self.assertEqual(answer.status_code, 409)
        self.assertEqual(console.services.calls, [])

    async def test_markdown_alone_leaves_nothing_to_say(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/speak", json={"text": "**"})
        self.assertEqual(answer.status_code, 422)
        self.assertEqual(console.services.calls, [])

    async def test_a_reply_longer_than_the_limit_is_refused(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/me/speech/speak", json={"text": "x" * 2001})
            unknown = await api.post("/admin/api/me/speech/speak", json={"text": "Hello.", "mood": "happy"})
        self.assertEqual(answer.status_code, 422)
        self.assertEqual(unknown.status_code, 422)
        self.assertEqual(console.services.calls, [])


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class SpeechStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM speech_calls"))

    async def record(self, kind: str, ms: float, ok: bool = True, days: int = 0) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO speech_calls (created_at, username, kind, ms, ok, chars)
                VALUES (now() - make_interval(days => :days), 'hugo', :kind, :ms, :ok, 10)
            """), {"days": days, "kind": kind, "ms": ms, "ok": ok})

    async def test_a_window_of_speech_calls_says_how_many_failed_and_how_slow_they_were(self):
        for ms in (100.0, 200.0, 300.0):
            await self.record("stt", ms)
        await self.record("stt", 900.0, ok=False)
        await self.record("tts", 50.0)
        summary = await telemetry.speech_summary(self.engine, hours=1)
        self.assertEqual((summary["stt"]["calls"], summary["stt"]["failed"]), (4, 1))
        self.assertAlmostEqual(summary["stt"]["p95_ms"], 810.0, delta=1)
        self.assertEqual((summary["tts"]["calls"], summary["tts"]["failed"]), (1, 0))
        self.assertAlmostEqual(summary["tts"]["p95_ms"], 50.0, delta=0.01)

    async def test_a_window_with_no_calls_reports_none_rather_than_a_latency(self):
        summary = await telemetry.speech_summary(self.engine)
        self.assertEqual(summary, {"stt": {"calls": 0, "failed": 0, "p95_ms": None},
                                   "tts": {"calls": 0, "failed": 0, "p95_ms": None}})

    async def test_the_retention_job_forgets_speech_calls_older_than_the_window(self):
        await self.record("tts", 50.0, days=40)
        await self.record("tts", 60.0)
        await prune_traces(self.engine, 30)
        async with self.engine.connect() as connection:
            kept = await connection.scalar(text("SELECT count(*) FROM speech_calls WHERE ms = 50"))
            recent = await connection.scalar(text("SELECT count(*) FROM speech_calls WHERE ms = 60"))
        self.assertEqual((kept, recent), (0, 1))
