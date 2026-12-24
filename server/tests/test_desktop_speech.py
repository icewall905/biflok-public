"""DB-10: the Desktop app's two speech routes, on the console's client and its limiter.

The routes run through the real application (`create_app`) with the Desktop router mounted
beside the console's own speech routes, so both surfaces are exercised against one state:
`state.speech_transport` is a fake backend pair that records every request, `state.db` is the
disposable database the token check and the `speech_calls` bookkeeping need, and the console's
signed-in person is a dependency override whose name is this test's person key — which is how
one rate-limit window can be filled from the app and refused from the console.
"""

import json
import os
import unittest
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from biflok import api_tokens, auth, db, speech_api
from biflok.api import create_app
from biflok.desktop import speech as desktop_speech
from biflok.settings_store import SecretBox

TRANSCRIBE = "/v1/desktop/transcribe"
SPEAK = "/v1/desktop/speak"
CONSOLE_TRANSCRIBE = "/admin/api/me/speech/transcribe"
MODEL = "cohere-transcribe-2.0-vllm"
NOW = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)


def wav(seconds: float = 1.0, rate: int = 16_000, channels: int = 1) -> bytes:
    """A silent PCM16 WAV file. The app records 16 kHz mono; the tests vary both."""
    data = b"\x00\x00" * int(seconds * rate) * channels
    block = 2 * channels
    return (b"RIFF" + (36 + len(data)).to_bytes(4, "little") + b"WAVE"
            + b"fmt " + (16).to_bytes(4, "little") + (1).to_bytes(2, "little")
            + channels.to_bytes(2, "little") + rate.to_bytes(4, "little")
            + (rate * block).to_bytes(4, "little") + block.to_bytes(2, "little")
            + (16).to_bytes(2, "little") + b"data" + len(data).to_bytes(4, "little") + data)


class Backends:
    """Both speech backends behind one transport, recording every request it answers."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.text = "Hello there."
        self.audio = b"ID3 a small mp3"
        self.mime = "audio/mpeg"
        self.refuse: dict[str, int] = {}

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            if request.url.path in self.refuse:
                return httpx.Response(self.refuse[request.url.path], text="refused")
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": MODEL}]})
            if request.url.path == "/v1/audio/transcriptions":
                return httpx.Response(200, json={"text": self.text})
            if request.url.path == "/v1/audio/speech":
                return httpx.Response(200, content=self.audio,
                                      headers={"content-type": self.mime})
            return httpx.Response(404, text="no such route")

        return httpx.MockTransport(handle)

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.calls]

    def body(self, path: str) -> httpx.Request:
        return next(request for request in self.calls if request.url.path == path)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test",
                     "requires the disposable test database")
class DesktopSpeechCase(unittest.IsolatedAsyncioTestCase):
    """One application, one person with a Desktop token, and a fake pair of backends."""

    async def asyncSetUp(self) -> None:
        suffix = uuid4().hex[:8]
        self.person = f"desktop-speech-{suffix}"
        self.username = self.person
        self.engine: AsyncEngine = create_async_engine(db.database_url(), poolclass=NullPool)
        self.addAsyncCleanup(self.engine.dispose)
        self.backends = Backends()
        self.tokens: list[int] = []
        await self.create_people()
        self.addAsyncCleanup(self.remove_rows)
        await self.save_settings()
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.secret_box = SecretBox(None)
        self.app.state.speech_transport = self.backends.transport()
        self.app.include_router(desktop_speech.router)
        self.app.dependency_overrides[auth.session_user] = (
            lambda: {"username": self.username, "role": "viewer"})
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))

    # -- Fixtures ----------------------------------------------------------------------------

    async def create_people(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:person, 'Desktop app', 'adult')"
            ), {"person": self.person})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:person, 'console_user', :username, 'verified')
            """), {"person": self.person, "username": self.username})
            # A full token is only live while its creator is an administrator, which is how
            # this suite meets a `full` token that has nobody for a desktop session to act as.
            await connection.execute(text("""
                INSERT INTO local_users (username, role, password_hash)
                VALUES (:username, 'admin', 'not-a-real-hash')
            """), {"username": self.username})
        wanted = {
            "token": {"scope": "limited", "person_key": self.person, "can_desktop": True},
            "plain": {"scope": "limited", "person_key": self.person},
            "revoked": {"scope": "limited", "person_key": self.person, "can_desktop": True},
            "full": {"scope": "full", "person_key": None, "can_desktop": True},
        }
        for name, options in wanted.items():
            created = await api_tokens.create(self.engine, name=f"Desktop speech {name}",
                                              created_by=self.username, **options)
            self.tokens.append(created["id"])
            setattr(self, name, created["token"])
            setattr(self, f"{name}_id", created["id"])
        await api_tokens.revoke(self.engine, self.revoked_id, username=self.username,
                                is_admin=True)

    async def save_settings(self, *, speech: dict | None = None,
                            desktop: dict | None = None) -> None:
        """The two settings rows these routes read, replaced rather than merged."""
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO settings (key, value, updated_by)
                VALUES ('speech', CAST(:value AS jsonb), 'desktop-speech-test')
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value,
                    updated_at = now(), updated_by = EXCLUDED.updated_by
            """), {"value": json.dumps({
                "enabled": True, "stt_language": "en", "tts_voice": "jarvis",
                "tts_format": "mp3", **(speech or {}),
            })})
            await connection.execute(text("DELETE FROM settings WHERE key = 'desktop'"))
            if desktop is not None:
                await connection.execute(text("""
                    INSERT INTO settings (key, value, updated_by)
                    VALUES ('desktop', CAST(:value AS jsonb), 'desktop-speech-test')
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """), {"value": json.dumps(desktop)})

    async def remove_rows(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM speech_calls WHERE username = :person"), {"person": self.person})
            await connection.execute(
                text("DELETE FROM desktop_sessions WHERE token_id = ANY(:ids)"), {"ids": self.tokens})
            await connection.execute(
                text("DELETE FROM api_token_audit WHERE token_id = ANY(:ids)"), {"ids": self.tokens})
            await connection.execute(
                text("DELETE FROM api_tokens WHERE id = ANY(:ids)"), {"ids": self.tokens})
            await connection.execute(
                text("DELETE FROM person_identities WHERE person_key = :person"),
                {"person": self.person})
            await connection.execute(
                text("DELETE FROM people WHERE key = :person"), {"person": self.person})
            await connection.execute(
                text("DELETE FROM local_users WHERE username = :username"),
                {"username": self.username})
            await connection.execute(
                text("DELETE FROM settings WHERE key = 'speech' AND updated_by = 'desktop-speech-test'"))
            await connection.execute(
                text("DELETE FROM settings WHERE key = 'desktop' AND updated_by = 'desktop-speech-test'"))

    # -- Driving the routes ------------------------------------------------------------------

    def headers(self, token: str | None) -> dict[str, str]:
        return {"authorization": f"Bearer {token}"} if token else {}

    async def transcribe(self, token: str | None = None, content: bytes | None = None,
                         **kwargs) -> httpx.Response:
        return await self.api.post(TRANSCRIBE, content=wav() if content is None else content,
                                   headers=self.headers(self.token if token is None else token),
                                   **kwargs)

    async def speak(self, body: dict | None = None, token: str | None = None) -> httpx.Response:
        return await self.api.post(SPEAK, json=body if body is not None else {"text": "Hello."},
                                   headers=self.headers(self.token if token is None else token))

    async def speech_calls(self) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT username, kind, ms, ok, error, audio_ms, chars, source
                FROM speech_calls WHERE username = :person ORDER BY id
            """), {"person": self.person})
            return [dict(row) for row in rows.mappings()]


class TokenTests(DesktopSpeechCase):
    """02's auth: a live token, `can_desktop`, and a person to act as — on both routes."""

    async def test_every_way_a_token_can_be_refused_is_one_401(self):
        cases = {
            "no Authorization header": {},
            "not a bearer scheme": {"authorization": f"Basic {self.token}"},
            "an unknown token": {"authorization": f"Bearer rtn_{'n' * 32}"},
            "a revoked token": self.headers(self.revoked),
            "a token without can_desktop": self.headers(self.plain),
            "a full token with nobody to act as": self.headers(self.full),
        }
        for label, headers in cases.items():
            with self.subTest(label):
                for path in (TRANSCRIBE, SPEAK):
                    response = await self.api.post(
                        path, content=wav() if path == TRANSCRIBE else None,
                        json=None if path == TRANSCRIBE else {"text": "Hello."}, headers=headers,
                    )
                    self.assertEqual(response.status_code, 401, response.text)
                    self.assertEqual(response.headers["www-authenticate"], "Bearer")
                    self.assertEqual(response.json()["detail"], desktop_speech.TOKEN_REFUSED)
                    # The header is a secret (06 §6.5): it never comes back, in any form.
                    for token in (self.token, self.revoked, self.plain, self.full):
                        self.assertNotIn(token, response.text)
        self.assertEqual(self.backends.calls, [], "a refused token reaches no backend")
        self.assertEqual(await self.speech_calls(), [])

    async def test_a_desktop_token_may_transcribe_and_speak(self):
        heard = await self.transcribe()
        self.assertEqual(heard.status_code, 200, heard.text)
        self.assertEqual(heard.json(), {"text": "Hello there.", "language": "en"})
        spoken = await self.speak()
        self.assertEqual(spoken.status_code, 200, spoken.text)
        self.assertEqual(spoken.content, self.backends.audio)

    async def test_the_refusal_is_logged_without_the_header(self):
        with self.assertLogs("biflok.desktop", level="WARNING") as logged:
            self.assertEqual((await self.transcribe(self.plain)).status_code, 401)
        self.assertTrue(logged.output)
        self.assertNotIn(self.plain, "\n".join(logged.output))


class TranscribeTests(DesktopSpeechCase):
    """`POST /v1/desktop/transcribe`: one WAV in, `{text, language}` out."""

    async def test_a_recording_comes_back_as_text_and_its_language(self):
        response = await self.transcribe()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"text": "Hello there.", "language": "en"})
        sent = self.backends.body("/v1/audio/transcriptions")
        self.assertIn(b'name="file"', sent.content)
        self.assertIn(b'name="language"', sent.content)
        self.assertIn(MODEL.encode(), sent.content)
        row = (await self.speech_calls())[-1]
        self.assertEqual((row["kind"], row["ok"], row["source"]), ("stt", True, "desktop"))
        self.assertEqual(row["username"], self.person)
        self.assertAlmostEqual(row["audio_ms"], 1000.0, delta=5)

    async def test_a_recording_larger_than_a_request_is_refused_before_the_backend(self):
        response = await self.transcribe(content=b"\x00" * (speech_api.MAX_AUDIO_BYTES + 1))
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["detail"], speech_api.TOO_BIG)
        self.assertEqual(self.backends.calls, [])
        self.assertEqual(await self.speech_calls(), [])

    async def test_something_that_is_not_a_wav_is_refused(self):
        response = await self.transcribe(content=b"not a wav at all")
        self.assertEqual(response.status_code, 415)
        self.assertEqual(response.json()["detail"], speech_api.NOT_WAV)
        self.assertEqual(self.backends.calls, [])

    async def test_a_recording_longer_than_a_minute_is_refused(self):
        response = await self.transcribe(content=wav(61))
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["detail"], speech_api.TOO_LONG)
        self.assertEqual(self.backends.calls, [])

    async def test_a_wav_in_another_layout_is_refused(self):
        for layout in ({"rate": 8_000}, {"channels": 2}, {"rate": 44_100, "channels": 2}):
            with self.subTest(**layout):
                response = await self.transcribe(content=wav(1.0, **layout))
                self.assertEqual(response.status_code, 415, response.text)
                self.assertEqual(response.json()["detail"], desktop_speech.NOT_DESKTOP_WAV)
        self.assertEqual(self.backends.calls, [])

    async def test_a_backend_that_fails_is_503_and_still_counted(self):
        self.backends.refuse["/v1/audio/transcriptions"] = 500
        response = await self.transcribe()
        self.assertEqual(response.status_code, 503)
        self.assertIn("500", response.json()["detail"])
        row = (await self.speech_calls())[-1]
        self.assertEqual((row["kind"], row["ok"], row["source"]), ("stt", False, "desktop"))
        self.assertIn("500", row["error"])

    async def test_a_turned_off_speech_backend_is_a_conflict(self):
        await self.save_settings(speech={"enabled": False})
        response = await self.transcribe()
        self.assertEqual(response.status_code, 409)
        self.assertIn("turned off", response.json()["detail"])
        self.assertEqual(self.backends.calls, [])

    async def test_a_switched_off_desktop_bee_refuses_the_routes(self):
        await self.save_settings(desktop={"enabled": False})
        for response in (await self.transcribe(), await self.speak()):
            self.assertEqual(response.status_code, 403, response.text)
            self.assertEqual(response.json()["detail"], desktop_speech.DISABLED)
        self.assertEqual(self.backends.calls, [])


class SpeakTests(DesktopSpeechCase):
    """`POST /v1/desktop/speak`: `{text, voice?}` in, the backend's audio out."""

    async def test_a_reply_is_spoken_and_its_markdown_dropped(self):
        response = await self.speak({"text": "**Good evening.**\n\n- The door is locked."})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "audio/mpeg")
        self.assertIn("x-speech-ms", {name.lower() for name in response.headers})
        self.assertEqual(response.content, self.backends.audio)
        sent = json.loads(self.backends.body("/v1/audio/speech").content)
        self.assertNotIn("**", sent["input"])
        self.assertNotIn("- ", sent["input"])
        self.assertIn("Good evening.", sent["input"])
        self.assertEqual((sent["voice"], sent["response_format"]), ("jarvis", "mp3"))
        row = (await self.speech_calls())[-1]
        self.assertEqual((row["kind"], row["ok"], row["source"]), ("tts", True, "desktop"))
        self.assertEqual(row["chars"], len(sent["input"]))

    async def test_a_chosen_voice_is_the_one_asked_for(self):
        response = await self.speak({"text": "Hello.", "voice": "nova"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(json.loads(self.backends.body("/v1/audio/speech").content)["voice"],
                         "nova")

    async def test_a_reply_longer_than_the_limit_or_not_shaped_like_one_is_refused(self):
        for body in ({"text": "x" * 2001}, {"text": "Hello.", "mood": "happy"}, {"text": ""},
                     {"voice": "nova"}):
            with self.subTest(body=list(body)):
                self.assertEqual((await self.speak(body)).status_code, 422)
        self.assertEqual(self.backends.calls, [])

    async def test_markdown_alone_leaves_nothing_to_say(self):
        response = await self.speak({"text": "**"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.backends.calls, [])

    async def test_a_backend_that_fails_is_503_and_still_counted(self):
        self.backends.refuse["/v1/audio/speech"] = 503
        response = await self.speak()
        self.assertEqual(response.status_code, 503)
        row = (await self.speech_calls())[-1]
        self.assertEqual((row["kind"], row["ok"], row["source"]), ("tts", False, "desktop"))


class SharedLimitTests(DesktopSpeechCase):
    """The console's limiter and client are the ones these routes use — nothing of their own."""

    async def test_both_routes_draw_from_the_console_s_limiter(self):
        self.assertIsNone(getattr(self.app.state, "speech_call_limit", None),
                          "nothing is built until a call is made")
        await self.transcribe()
        held = speech_api.limiter(self.app.state)
        self.assertIs(self.app.state.speech_call_limit, held)
        self.assertEqual(list(held.calls), [self.person], "keyed by the person the token is for")
        await self.speak()
        self.assertEqual(len(held.calls[self.person]), 2, "both routes share one window")
        self.assertEqual(self.backends.paths,
                         ["/v1/models", "/v1/audio/transcriptions", "/v1/audio/speech"])

    async def test_a_window_filled_from_the_app_refuses_the_console_and_the_app(self):
        held = speech_api.limiter(self.app.state)
        self.assertEqual(held.limit, speech_api.CALLS_PER_MINUTE, "30 a minute, as the console")
        # Two places instead of thirty: the window is the test's, not the wall clock's.
        held.limit = 2
        for _ in range(2):
            self.assertEqual((await self.transcribe(content=wav(0.1))).status_code, 200)
        refused = await self.speak()
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(refused.json()["detail"], speech_api.TOO_MANY)
        # The same person, through the console's own route and the same window.
        console = await self.api.post(CONSOLE_TRANSCRIBE, content=wav(0.1))
        self.assertEqual(console.status_code, 429, console.text)
        self.assertEqual(console.json()["detail"], speech_api.TOO_MANY)
        self.assertEqual(self.backends.paths.count("/v1/audio/transcriptions"), 2)

    async def test_the_console_route_still_records_its_own_calls_as_chat(self):
        # The additive factoring changed nothing the console does: same route, same row.
        response = await self.api.post(CONSOLE_TRANSCRIBE, content=wav(0.5))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(response.json()), {"text", "ms", "model"})
        row = (await self.speech_calls())[-1]
        self.assertEqual((row["kind"], row["source"]), ("stt", "chat"))
