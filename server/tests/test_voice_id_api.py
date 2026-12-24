"""The Voice ID console API: the shapes the page reads, and the refusals it can get.

Every request here goes through an ``httpx.MockTransport`` that the app is handed as
``state.voice_id_transport`` (Home Assistant) and ``state.voice_id_backend_transport`` (the
speaker ID backend), so no Home Assistant and no speaker ID backend is contacted. The
settings table and the person registry are answered by a fake engine, which records every
write; one test reads them from the disposable database instead, because a voice linked to
a person is a real row.
"""

import json
import os
import unittest
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.settings_store import SecretBox, save_home_assistant, save_voice_id

HA_URL = "http://ha.example:8123"
BACKEND_URL = "http://198.51.100.16:10351"
DEVICE = "0d568d0887414acfee821fb0d94674fe"
SENSOR = "sensor.assist_speaker_id_enrollment"
# A token no response and no log line may ever carry.
TOKEN = "sentinel-speaker-id-token"
HA_TOKEN = "sentinel-home-assistant-token"
NOW = datetime(2026, 12, 10, 9, 30, tzinfo=timezone.utc)
SPEAKERS = [
    {"id": "hugo", "name": "Hugo", "threshold": 0.72, "samples": 3, "recordings": 4, "seconds": 9.5},
    {"id": "mila", "name": "Mila", "threshold": 0.66, "samples": 0, "recordings": 0, "seconds": 0.0},
]
ATTRIBUTES = {"speaker": "hugo", "name": "Hugo", "satellite": "assist_satellite.office",
              "done": 3, "count": 10, "total": 5, "target": 10}
ROUTES = [
    ("GET", "/admin/api/voice-id/settings", None),
    ("PUT", "/admin/api/voice-id/settings", {"device_id": DEVICE}),
    ("POST", "/admin/api/voice-id/settings/test", None),
    ("GET", "/admin/api/voice-id/devices", None),
    ("GET", "/admin/api/voice-id/satellites", None),
    ("GET", "/admin/api/voice-id/speakers", None),
    ("GET", "/admin/api/voice-id/status", None),
    ("POST", "/admin/api/voice-id/enrollment",
     {"person_key": "hugo", "count": 10, "satellite": "assist_satellite.office"}),
    ("DELETE", "/admin/api/voice-id/enrollment", None),
    ("POST", "/admin/api/voice-id/speakers/hugo/reset", None),
    ("DELETE", "/admin/api/voice-id/speakers/hugo", None),
    ("DELETE", "/admin/api/voice-id/speakers/hugo/samples/1", None),
    ("POST", "/admin/api/voice-id/speakers/hugo/samples/last", None),
    ("POST", "/admin/api/voice-id/calibrate", {"apply": False}),
]


class Home:
    """A Home Assistant that answers the templates and records every service call."""

    def __init__(self, *, state: str = "recording") -> None:
        self.calls: list[dict] = []
        self.state = state
        self.attributes = dict(ATTRIBUTES)
        self.answers: dict[str, object] = {"add_last_sample": {"score": 0.93}}
        self.refuse: dict[str, int] = {}
        # What the real integration passes on to the backend, for the tests that need it.
        self.effect = None
        self.states = [
            {"entity_id": "assist_satellite.office", "state": "idle", "attributes": {"friendly_name": "Office"}},
            {"entity_id": "assist_satellite.hall", "state": "idle", "attributes": {"friendly_name": "Hall"}},
            {"entity_id": "light.kitchen", "state": "on", "attributes": {"friendly_name": "Kitchen"}},
        ]
        self.areas = [{"entity_id": "assist_satellite.office", "area": "Office"},
                      {"entity_id": "assist_satellite.hall", "area": ""}]

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content or b"{}")
            self.calls.append({"method": request.method, "path": request.url.path,
                               "query": request.url.query, "body": body})
            if request.url.path == "/api/states":
                return httpx.Response(200, json=self.states)
            if request.url.path == "/api/template":
                template = str(body.get("template", ""))
                if "integration_entities('speaker_id')" in template:
                    return httpx.Response(200, text=json.dumps([
                        {"id": DEVICE, "name": "Assist Speaker ID"}, {"id": None, "name": ""},
                    ]))
                if "device_entities(" in template:
                    return httpx.Response(200, text=json.dumps([
                        {"entity_id": SENSOR, "state": self.state, **self.attributes},
                    ]))
                if "area_name(" in template:
                    return httpx.Response(200, text=json.dumps(self.areas))
                return httpx.Response(400, text="fixture does not know that template")
            service = request.url.path.rsplit("/", 1)[-1]
            if service in self.refuse:
                return httpx.Response(self.refuse[service], text="fixture refusal")
            if self.effect is not None:
                self.effect(service, body)
            return httpx.Response(200, json={"changed_states": [],
                                             "service_response": self.answers.get(service)})

        return httpx.MockTransport(handle)

    @property
    def services(self) -> list[str]:
        return [call["path"].rsplit("/", 1)[-1] for call in self.calls if "/api/services/" in call["path"]]

    def service_call(self, service: str) -> dict:
        return next(call for call in self.calls if call["path"].endswith("/" + service))


class SpeakerStore:
    """The wyoming-speaker-id API: its voices, and what each request asked of them."""

    def __init__(self) -> None:
        self.speakers = [dict(row) for row in SPEAKERS]
        self.requests: list[tuple[str, str, bytes]] = []
        self.info = {"version": "0.8.0", "model": "wespeaker", "threshold": 0.7,
                     "speakers": len(SPEAKERS), "enrollment": None}
        self.refuse: dict[str, int] = {}

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append((request.method, request.url.path, request.url.query))
            if request.url.path in self.refuse:
                return httpx.Response(self.refuse[request.url.path], text="fixture refusal")
            if request.url.path == "/api/info":
                return httpx.Response(200, json=self.info)
            if request.url.path == "/api/speakers":
                return httpx.Response(200, json=self.speakers)
            if request.url.path == "/api/calibrate":
                return httpx.Response(200, json={"applied": bool(request.url.query),
                                                 "rows": [{"speaker": "hugo", "threshold": 0.7}]})
            found = self.voice(request.url.path)
            if found is None:
                return httpx.Response(404, json={"detail": "no such speaker"})
            if request.url.path.endswith("/samples/last"):
                found["samples"] += 1
                return httpx.Response(200, json=found)
            if "/samples/" in request.url.path:
                found["samples"] = max(0, found["samples"] - 1)
                return httpx.Response(200, json=found)
            if request.url.path.endswith("/reset"):
                found["samples"] = 0
                return httpx.Response(200, json=found)
            self.speakers.remove(found)
            return httpx.Response(204)

        return httpx.MockTransport(handle)

    def zero(self, speaker: str) -> None:
        """What a reset leaves a voice with, once Home Assistant has passed it on."""
        found = next((row for row in self.speakers if row["id"] == speaker), None)
        if found is not None:
            found["samples"] = 0

    def record(self, speaker: str) -> None:
        """What keeping one more sample leaves a voice with."""
        found = next((row for row in self.speakers if row["id"] == speaker), None)
        if found is not None:
            found["samples"] += 1

    def voice(self, path: str) -> dict | None:
        parts = path.strip("/").split("/")
        if len(parts) < 3 or parts[:2] != ["api", "speakers"]:
            return None
        return next((row for row in self.speakers if row["id"] == parts[2]), None)

    @property
    def writes(self) -> list[tuple[str, str]]:
        return [(method, path) for method, path, _ in self.requests if method != "GET"]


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

    def first(self) -> dict | None:
        return self.rows[0] if self.rows else None

    def __iter__(self):
        return iter(self.rows)


class Session:
    """One transaction of the fake store."""

    def __init__(self, database: "FakeDatabase") -> None:
        self.database = database

    async def __aenter__(self) -> "Session":
        return self

    async def __aexit__(self, *rest) -> bool:
        return False

    async def execute(self, statement, params=None) -> Rows:
        return self.database.result(" ".join(str(statement).split()), dict(params or {}))

    async def scalar(self, statement, params=None):
        return self.database.value(" ".join(str(statement).split()), dict(params or {}))


class FakeDatabase:
    """The settings table and the person registry, without PostgreSQL behind them.

    Every statement this API sends has its own answer here, and every write is recorded, so
    a test can say what was stored without a database. A statement the fixture does not
    know fails loudly rather than promising something the API never asked for.
    """

    def __init__(self, *, home: dict | None = None, voice: dict | None = None,
                 people: dict | None = None, identities: list | None = None) -> None:
        self.settings: dict[str, dict] = {}
        if home is not None:
            self.settings["home_assistant"] = home
        if voice is not None:
            self.settings["voice_id"] = voice
        self.people = dict(people or {})
        self.identities = [tuple(row) for row in identities or []]

    def connect(self) -> Session:
        return Session(self)

    def begin(self) -> Session:
        return Session(self)

    def result(self, sql: str, params: dict) -> Rows:
        if "INSERT INTO settings_revisions" in sql:
            self.writes().append(("revision", params["section"]))
            return Rows([])
        if "INSERT INTO settings" in sql:
            row = {"value": json.loads(params["value"]), "updated_at": NOW, "updated_by": params["author"]}
            self.settings[params["key"]] = row
            self.writes().append(("setting", params["key"]))
            return Rows([row])
        if sql.startswith("SELECT value, updated_at, updated_by FROM settings"):
            stored = self.settings.get(params["key"])
            return Rows([stored] if stored is not None else [])
        if sql.startswith("SELECT value FROM settings"):
            stored = self.settings.get(params["key"])
            return Rows([{"value": stored["value"]}] if stored is not None else [])
        if "FROM people p WHERE p.enabled" in sql:
            return Rows([{"key": key, "display_name": name,
                          "speaker_id": next((value for _, value, person, _ in self.identities
                                              if person == key), None)}
                         for key, name in sorted(self.people.items())])
        if "FROM person_identities i" in sql:
            return Rows([{"value": value, "key": key, "display_name": self.people[key]}
                         for _, value, key, _trust in self.identities
                         if key in self.people])
        if "INSERT INTO person_identities" in sql:
            self.writes().append(("identity", params["value"]))
            if not any(kind == "speaker_id" and value == params["value"]
                       for kind, value, _, _ in self.identities):
                self.identities.append(("speaker_id", params["value"], params["key"], "recognized"))
            return Rows([])
        if "DELETE FROM person_identities" in sql:
            self.writes().append(("unlinked", params["value"]))
            self.identities = [row for row in self.identities
                               if not (row[0] == "speaker_id" and row[1] == params["value"])]
            return Rows([])
        raise AssertionError(f"The fixture does not know this statement: {sql}")

    def value(self, sql: str, params: dict):
        if sql.startswith("SELECT display_name FROM people"):
            return self.people.get(params["key"])
        if "FROM person_identities" in sql:
            return next((value for _, value, person, _ in self.identities
                         if person == params["key"]), None)
        raise AssertionError(f"The fixture does not know this statement: {sql}")

    def writes(self) -> list:
        if not hasattr(self, "recorded"):
            self.recorded: list[tuple[str, str]] = []
        return self.recorded


def stored_home(box: SecretBox, *, url: str | None = HA_URL, token: str | None = HA_TOKEN) -> dict:
    return {"value": {"url": url, "verify_tls": True, "token": box.encrypt(token) if token else None},
            "updated_at": NOW, "updated_by": "admin"}


def stored_voice(box: SecretBox, *, backend_url: str | None = BACKEND_URL, token: str | None = TOKEN,
                 device_id: str | None = DEVICE) -> dict:
    return {"value": {"backend_url": backend_url, "device_id": device_id,
                      "token": box.encrypt(token) if token else None},
            "updated_at": NOW, "updated_by": "admin"}


class Console:
    """The API with a signed-in administrator, faked upstreams and a faked store."""

    def __init__(self, *, database: FakeDatabase | None = None, role: str = "admin",
                 sensor: str = "recording", box: SecretBox | None = None) -> None:
        self.box = box if box is not None else SecretBox(Fernet.generate_key().decode())
        self.database = database if database is not None else FakeDatabase(
            home=stored_home(self.box), voice=stored_voice(self.box),
            people={"hugo": "Hugo", "mila": "Mila"},
            identities=[("speaker_id", "hugo", "hugo", "recognized")],
        )
        self.home = Home(state=sensor)
        self.backend = SpeakerStore()
        self.app = create_app()
        self.app.state.db = self.database
        self.app.state.secret_box = self.box
        self.app.state.voice_id_transport = self.home.transport()
        self.app.state.voice_id_backend_transport = self.backend.transport()
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": "admin", "role": role}

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://console.test")


class AuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_route_is_refused_to_anyone_who_is_not_an_administrator(self):
        console = Console(role="viewer")
        async with console.client() as api:
            for method, path, body in ROUTES:
                answer = await api.request(method, path, json=body)
                self.assertEqual(answer.status_code, 403, f"{method} {path}")
                self.assertEqual(answer.json()["detail"], "Administrator access required")
        self.assertFalse(console.home.calls)
        self.assertEqual(console.backend.requests, [])


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_settings_view_names_the_backend_and_the_device_but_never_the_token(self):
        console = Console()
        async with console.client() as api:
            view = (await api.get("/admin/api/voice-id/settings")).json()
        self.assertEqual(view["backend_url"], BACKEND_URL)
        self.assertEqual(view["device_id"], DEVICE)
        self.assertTrue(view["has_token"])
        self.assertEqual((view["updated_at"], view["updated_by"]), (NOW.isoformat(), "admin"))
        self.assertNotIn(TOKEN, json.dumps(view))

    async def test_an_unsaved_console_reports_empty_settings_rather_than_refusing(self):
        console = Console(database=FakeDatabase())
        async with console.client() as api:
            answer = await api.get("/admin/api/voice-id/settings")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json(), {"backend_url": None, "has_token": False, "device_id": None,
                                         "updated_at": None, "updated_by": None})

    async def test_saving_a_device_keeps_the_stored_token_and_clearing_it_stores_none(self):
        console = Console()
        async with console.client() as api:
            saved = await api.put("/admin/api/voice-id/settings", json={"device_id": "anotherdevice"})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual((saved.json()["device_id"], saved.json()["has_token"]), ("anotherdevice", True))
            stored = console.database.settings["voice_id"]["value"]
            self.assertEqual(console.box.decrypt(stored["token"]), TOKEN)
            self.assertEqual(stored["backend_url"], BACKEND_URL)
            cleared = await api.put("/admin/api/voice-id/settings", json={"token": ""})
            self.assertFalse(cleared.json()["has_token"])
            self.assertIsNone(console.database.settings["voice_id"]["value"]["token"])
            self.assertEqual(console.database.settings["voice_id"]["value"]["device_id"], "anotherdevice")
        self.assertIn(("revision", "voice_id"), console.database.writes())

    async def test_settings_that_cannot_be_saved_or_read_are_a_conflict(self):
        console = Console()
        console.app.state.secret_box = SecretBox(None)
        async with console.client() as api:
            unkeyed = await api.put("/admin/api/voice-id/settings", json={"token": "a-new-token"})
        self.assertEqual(unkeyed.status_code, 409)
        self.assertIn("BIFLOK_SECRET_KEY", unkeyed.json()["detail"])
        self.assertNotIn("a-new-token", unkeyed.text)

        other = Console(database=FakeDatabase(
            home=stored_home(SecretBox(Fernet.generate_key().decode())),
            voice=stored_voice(SecretBox(Fernet.generate_key().decode())),
        ))
        async with other.client() as api:
            unreadable = await api.get("/admin/api/voice-id/status")
        self.assertEqual(unreadable.status_code, 409)
        self.assertIn("different BIFLOK_SECRET_KEY", unreadable.json()["detail"])

    async def test_settings_input_is_validated(self):
        console = Console()
        async with console.client() as api:
            for body in ({"backend_url": "ftp://speaker-id"}, {"backend_url": "http://user:secret@host"},
                         {"token": "x" * 4097}, {"device_id": "not a device"}, {"unexpected": 1}):
                answer = await api.put("/admin/api/voice-id/settings", json=body)
                self.assertEqual(answer.status_code, 422, body)
                self.assertNotIn("secret@host", answer.text)


class MissingSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_home_assistant_is_asked_for_before_a_round(self):
        box = SecretBox(Fernet.generate_key().decode())
        console = Console(box=box, database=FakeDatabase(voice=stored_voice(box)))
        async with console.client() as api:
            for path in ("/devices", "/satellites", "/status"):
                answer = await api.get("/admin/api/voice-id" + path)
                self.assertEqual(answer.status_code, 409, path)
                self.assertEqual(answer.json()["detail"], "Save the Home Assistant URL and access token first.")
        self.assertFalse(console.home.calls)

    async def test_the_backend_and_the_device_are_asked_for_before_a_round(self):
        box = SecretBox(Fernet.generate_key().decode())
        console = Console(box=box, database=FakeDatabase(home=stored_home(box)))
        async with console.client() as api:
            unset = await api.get("/admin/api/voice-id/speakers")
            self.assertEqual(unset.status_code, 409)
            self.assertEqual(unset.json()["detail"], "Save the speaker ID backend URL and access token first.")
            for path in ("/status", "/enrollment"):
                answer = await api.request("GET" if path == "/status" else "POST", "/admin/api/voice-id" + path,
                                           json=None if path == "/status" else {
                                               "person_key": "hugo", "satellite": "assist_satellite.office"})
                self.assertEqual(answer.status_code, 409, path)
        undecided = Console(box=box, database=FakeDatabase(home=stored_home(box),
                                                           voice=stored_voice(box, device_id=None)))
        async with undecided.client() as api:
            answer = await api.get("/admin/api/voice-id/status")
        self.assertEqual(answer.status_code, 409)
        self.assertEqual(answer.json()["detail"], "Choose the Speaker ID device first.")
        self.assertFalse(undecided.home.calls)


class ListTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_devices_the_satellites_and_their_rooms(self):
        console = Console()
        async with console.client() as api:
            devices = await api.get("/admin/api/voice-id/devices")
            satellites = await api.get("/admin/api/voice-id/satellites")
        self.assertEqual(devices.json(), {"devices": [{"id": DEVICE, "name": "Assist Speaker ID"}]})
        self.assertEqual(satellites.json(), {"satellites": [
            {"entity_id": "assist_satellite.hall", "name": "Hall", "area": None},
            {"entity_id": "assist_satellite.office", "name": "Office", "area": "Office"},
        ]})

    async def test_speakers_are_listed_with_the_person_each_voice_belongs_to(self):
        console = Console()
        async with console.client() as api:
            answer = await api.get("/admin/api/voice-id/speakers")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json(), {
            "speakers": [
                {"id": "hugo", "name": "Hugo", "threshold": 0.72, "samples": 3, "recordings": 4,
                 "seconds": 9.5, "person": {"key": "hugo", "display_name": "Hugo"}},
                {"id": "mila", "name": "Mila", "threshold": 0.66, "samples": 0, "recordings": 0,
                 "seconds": 0.0, "person": None},
            ],
            "people": [
                {"key": "hugo", "display_name": "Hugo", "speaker_id": "hugo"},
                {"key": "mila", "display_name": "Mila", "speaker_id": None},
            ],
        })
        self.assertNotIn(TOKEN, answer.text)


class StatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_recording_sensor_reports_the_round_in_progress(self):
        console = Console()
        async with console.client() as api:
            answer = await api.get("/admin/api/voice-id/status")
        self.assertEqual(answer.json(), {"state": "recording", **ATTRIBUTES})

    async def test_an_idle_sensor_reports_no_round_at_all(self):
        console = Console(sensor="idle")
        async with console.client() as api:
            answer = await api.get("/admin/api/voice-id/status")
        self.assertEqual(answer.json(), {"state": "idle", "speaker": None, "name": None, "satellite": None,
                                         "done": None, "count": None, "total": None, "target": None})

    async def test_a_backend_that_cannot_answer_leaves_the_sensor_reading_alone(self):
        console = Console()
        console.backend.refuse["/api/info"] = 500
        async with console.client() as api:
            answer = await api.get("/admin/api/voice-id/status")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json(), {"state": "recording", **ATTRIBUTES})

    async def test_a_count_the_sensor_leaves_out_comes_from_the_backend(self):
        console = Console()
        console.home.attributes = {**ATTRIBUTES, "done": None, "total": None}
        console.backend.info["enrollment"] = {"speaker": "hugo", "done": 4, "total": 6}
        async with console.client() as api:
            answer = await api.get("/admin/api/voice-id/status")
        self.assertEqual((answer.json()["done"], answer.json()["total"]), (4, 6))
        self.assertEqual(answer.json()["count"], 10)


class EnrollmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_round_starts_through_home_assistant_and_links_the_voice(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/voice-id/enrollment", json={
                "person_key": "hugo", "count": 10, "satellite": "assist_satellite.office"})
        self.assertEqual(answer.status_code, 200)
        started = console.home.service_call("start_enrollment")
        self.assertEqual(started["query"], b"return_response")
        self.assertEqual(started["body"], {"speaker": "hugo", "name": "Hugo", "count": 10,
                                           "satellite": "assist_satellite.office"})
        self.assertIn(("identity", "hugo"), console.database.writes())
        self.assertEqual(answer.json(), {"state": "recording", **ATTRIBUTES})

    async def test_a_person_without_a_voice_gets_one_derived_from_their_key(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/voice-id/enrollment", json={
                "person_key": "mila", "count": 5, "satellite": "assist_satellite.hall"})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(console.home.service_call("start_enrollment")["body"]["speaker"], "mila")
        self.assertEqual(console.home.service_call("start_enrollment")["body"]["name"], "Mila")
        self.assertIn(("identity", "mila"), console.database.writes())

    async def test_a_voice_that_already_belongs_to_somebody_is_not_taken_over(self):
        box = SecretBox(Fernet.generate_key().decode())
        database = FakeDatabase(home=stored_home(box), voice=stored_voice(box),
                                people={"hugo": "Hugo", "mila": "Mila"},
                                identities=[("speaker_id", "hugo", "mila", "recognized")])
        console = Console(box=box, database=database)
        async with console.client() as api:
            answer = await api.post("/admin/api/voice-id/enrollment", json={
                "person_key": "hugo", "count": 2, "satellite": "assist_satellite.office"})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(database.identities, [("speaker_id", "hugo", "mila", "recognized")])

    async def test_an_unknown_person_is_a_404_before_anything_is_started(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/voice-id/enrollment", json={
                "person_key": "nobody", "count": 5, "satellite": "assist_satellite.hall"})
        self.assertEqual(answer.status_code, 404)
        self.assertEqual(answer.json()["detail"], "Person not found.")
        self.assertFalse(console.home.calls)

    async def test_an_enrollment_body_is_validated(self):
        console = Console()
        async with console.client() as api:
            for body in ({"person_key": "hugo", "count": 0, "satellite": "assist_satellite.hall"},
                         {"person_key": "hugo", "count": 51, "satellite": "assist_satellite.hall"},
                         {"person_key": "hugo", "count": 5, "satellite": "light.kitchen"},
                         {"person_key": "hugo", "satellite": "assist_satellite.hall", "extra": 1},
                         {"count": 5, "satellite": "assist_satellite.hall"}):
                answer = await api.post("/admin/api/voice-id/enrollment", json=body)
                self.assertEqual(answer.status_code, 422, body)
        self.assertFalse(console.home.calls)

    async def test_stopping_a_round_names_the_speaker_it_was_recording(self):
        console = Console()
        async with console.client() as api:
            with self.assertLogs("biflok.voice_id_api", level="INFO") as logs:
                answer = await api.delete("/admin/api/voice-id/enrollment")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(console.home.service_call("stop_enrollment")["body"], {})
        self.assertIn("stopped by admin for speaker hugo", "\n".join(logs.output))
        self.assertNotIn(TOKEN, "\n".join(logs.output))
        self.assertEqual(answer.json()["state"], "recording")

    async def test_a_home_assistant_refusal_is_a_502_with_a_short_message(self):
        console = Console()
        console.home.refuse["start_enrollment"] = 400
        async with console.client() as api:
            answer = await api.post("/admin/api/voice-id/enrollment", json={
                "person_key": "hugo", "count": 5, "satellite": "assist_satellite.hall"})
        self.assertEqual(answer.status_code, 502)
        self.assertIn("400", answer.json()["detail"])
        self.assertNotIn(HA_TOKEN, answer.text)
        self.assertNotIn(TOKEN, answer.text)
        self.assertNotIn(("identity", "hugo"), console.database.writes())


class VoiceActionTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_reset_goes_through_home_assistant_and_returns_the_voice(self):
        console = Console()
        console.home.effect = lambda service, body: console.backend.zero(body["speaker"])
        async with console.client() as api:
            with self.assertLogs("biflok.voice_id_api", level="INFO") as logs:
                answer = await api.post("/admin/api/voice-id/speakers/hugo/reset")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(console.home.service_call("reset_speaker")["body"], {"speaker": "hugo"})
        self.assertEqual((answer.json()["id"], answer.json()["samples"]), ("hugo", 0))
        self.assertEqual(answer.json()["person"], {"key": "hugo", "display_name": "Hugo"})
        self.assertIn("Voice hugo reset by admin", "\n".join(logs.output))

    async def test_a_delete_unlinks_the_person_only_when_asked(self):
        console = Console()
        async with console.client() as api:
            first = await api.delete("/admin/api/voice-id/speakers/hugo")
            self.assertEqual(first.json(), {"deleted": "hugo"})
            self.assertNotIn(("unlinked", "hugo"), console.database.writes())
            second = await api.delete("/admin/api/voice-id/speakers/hugo?unlink=1")
            self.assertEqual(second.json(), {"deleted": "hugo"})
        self.assertIn(("unlinked", "hugo"), console.database.writes())
        self.assertEqual(console.home.services, ["delete_speaker", "delete_speaker"])
        self.assertEqual(console.backend.writes, [])

    async def test_one_sample_is_removed_at_the_backend_and_the_voice_comes_back(self):
        console = Console()
        async with console.client() as api:
            with self.assertLogs("biflok.voice_id_api", level="INFO") as logs:
                answer = await api.delete("/admin/api/voice-id/speakers/hugo/samples/1")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(console.backend.writes, [("DELETE", "/api/speakers/hugo/samples/1")])
        self.assertEqual((answer.json()["id"], answer.json()["samples"]), ("hugo", 2))
        self.assertIn("Sample 1 of voice hugo deleted by admin", "\n".join(logs.output))
        self.assertEqual(console.database.writes(), [])
        self.assertFalse(console.home.calls)

    async def test_a_sample_the_voice_does_not_have_is_a_404_and_no_backend_write(self):
        console = Console()
        async with console.client() as api:
            beyond = await api.delete("/admin/api/voice-id/speakers/hugo/samples/3")
            unknown = await api.delete("/admin/api/voice-id/speakers/nobody/samples/0")
        self.assertEqual((beyond.status_code, beyond.json()["detail"]), (404, "That voice has no such sample."))
        self.assertEqual((unknown.status_code, unknown.json()["detail"]), (404, "That voice is not in the backend."))
        self.assertEqual(console.backend.writes, [])

    async def test_the_last_utterance_is_kept_with_the_score_it_earned(self):
        console = Console()
        console.home.effect = lambda service, body: console.backend.record(body["speaker"])
        async with console.client() as api:
            answer = await api.post("/admin/api/voice-id/speakers/hugo/samples/last")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(console.home.service_call("add_last_sample")["body"], {"speaker": "hugo"})
        self.assertEqual((answer.json()["samples"], answer.json()["score"]), (4, 0.93))

    async def test_calibration_returns_the_report_and_only_applies_when_told(self):
        console = Console()
        console.home.answers["calibrate"] = {"applied": False, "rows": [{"speaker": "hugo", "threshold": 0.7}]}
        async with console.client() as api:
            preview = await api.post("/admin/api/voice-id/calibrate", json={"apply": False})
            applied = await api.post("/admin/api/voice-id/calibrate", json={"apply": True})
        self.assertEqual(preview.json()["rows"], [{"speaker": "hugo", "threshold": 0.7}])
        self.assertEqual(applied.status_code, 200)
        calls = [call for call in console.home.calls if call["path"].endswith("/calibrate")]
        self.assertEqual([call["body"] for call in calls], [{"apply": False}, {"apply": True}])
        self.assertEqual(console.backend.requests, [])

    async def test_a_backend_failure_is_a_502_without_the_token(self):
        console = Console()
        console.backend.refuse["/api/speakers"] = 500
        async with console.client() as api:
            answer = await api.get("/admin/api/voice-id/speakers")
        self.assertEqual(answer.status_code, 502)
        self.assertEqual(answer.json()["detail"], "The speaker ID backend answered 500.")
        self.assertNotIn(TOKEN, answer.text)


class SettingsProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_healthy_pair_reports_both_sides(self):
        console = Console()
        async with console.client() as api:
            answer = await api.post("/admin/api/voice-id/settings/test")
        self.assertEqual(answer.json(), {
            "backend": {"ok": True, "version": "0.8.0", "speakers": 2, "error": None},
            "home_assistant": {"ok": True, "error": None},
        })
        self.assertEqual(console.home.service_call("list_speakers")["query"], b"return_response")
        self.assertEqual(console.home.service_call("list_speakers")["body"], {})

    async def test_each_side_reports_its_own_failure(self):
        console = Console()
        console.backend.refuse["/api/info"] = 500
        console.home.refuse["list_speakers"] = 400
        async with console.client() as api:
            answer = await api.post("/admin/api/voice-id/settings/test")
        self.assertFalse(answer.json()["backend"]["ok"])
        self.assertEqual(answer.json()["backend"]["error"], "The speaker ID backend answered 500.")
        self.assertFalse(answer.json()["home_assistant"]["ok"])
        self.assertIn("400", answer.json()["home_assistant"]["error"])
        self.assertNotIn(TOKEN, answer.text)
        self.assertNotIn(HA_TOKEN, answer.text)


class PathValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_speaker_id_the_backend_would_not_hold_is_refused_before_any_call(self):
        console = Console()
        async with console.client() as api:
            for speaker in ("Hugo", "hugo-not", "hugo.", "hugo%20office", "x" * 33):
                for method, suffix in (("POST", "/reset"), ("DELETE", ""), ("POST", "/samples/last"),
                                       ("DELETE", "/samples/0")):
                    answer = await api.request(method, f"/admin/api/voice-id/speakers/{speaker}{suffix}")
                    self.assertIn(answer.status_code, (404, 422), f"{method} {speaker}{suffix}")
        self.assertFalse(console.home.calls)
        self.assertEqual(console.backend.requests, [])

    async def test_a_speaker_id_cannot_smuggle_a_second_path_segment(self):
        console = Console()
        async with console.client() as api:
            for path in ("/speakers/hugo%2Fconfig/reset", "/speakers/%2E%2E/config",
                         "/speakers/hugo/samples/0/extra"):
                answer = await api.request("POST", "/admin/api/voice-id" + path)
                self.assertIn(answer.status_code, (404, 422), path)
        self.assertFalse(console.home.calls)
        self.assertEqual(console.backend.requests, [])

    async def test_a_sample_number_below_zero_is_refused_before_the_backend_is_asked(self):
        console = Console()
        async with console.client() as api:
            for sample in (-1, "-2", "three", "1.5"):
                answer = await api.delete(f"/admin/api/voice-id/speakers/hugo/samples/{sample}")
                self.assertEqual(answer.status_code, 422, sample)
        self.assertEqual(console.backend.requests, [])


class TokenHygieneTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_route_hands_the_token_back_or_writes_it_to_the_log(self):
        console = Console()
        async with console.client() as api:
            with self.assertLogs("biflok.voice_id_api", level="INFO") as logs:
                for method, path, body in ROUTES:
                    answer = await api.request(method, path, json=body)
                    self.assertLess(answer.status_code, 400, f"{method} {path}: {answer.text}")
                    self.assertNotIn(TOKEN, answer.text, f"{method} {path}")
                    self.assertNotIn(HA_TOKEN, answer.text, f"{method} {path}")
            stored = json.dumps(console.database.settings["voice_id"]["value"])
        self.assertTrue(logs.output)
        self.assertNotIn(TOKEN, "\n".join(logs.output))
        self.assertNotIn(HA_TOKEN, "\n".join(logs.output))
        self.assertNotIn(TOKEN, stored)


    async def test_a_refusing_upstream_never_echoes_a_token(self):
        console = Console()
        for path in ("/api/info", "/api/speakers", "/api/calibrate"):
            console.backend.refuse[path] = 500
        for service in ("start_enrollment", "stop_enrollment", "add_last_sample", "delete_speaker",
                        "reset_speaker", "list_speakers", "calibrate"):
            console.home.refuse[service] = 400
        async with console.client() as api:
            with self.assertLogs("biflok.voice_id_api", level="INFO") as logs:
                for method, path, body in ROUTES:
                    answer = await api.request(method, path, json=body)
                    self.assertIn(answer.status_code, (200, 404, 502), f"{method} {path}: {answer.text}")
                    self.assertNotIn(TOKEN, answer.text, f"{method} {path}")
                    self.assertNotIn(HA_TOKEN, answer.text, f"{method} {path}")
        printed = "\n".join(logs.output)
        self.assertNotIn(TOKEN, printed)
        self.assertNotIn(HA_TOKEN, printed)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class EnrollmentDatabaseTests(unittest.IsolatedAsyncioTestCase):
    """A voice enrolled for a person is a recognized identity, and unlink takes it away."""

    async def asyncSetUp(self):
        self.person = f"voice-fixture-{uuid4().hex[:12]}"
        self.speaker = self.person.replace("-", "_")
        self.engine = create_async_engine(database_url())
        self.box = SecretBox(Fernet.generate_key().decode())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.clean)
        await self.clean()
        await save_home_assistant(self.engine, "voice-fixture", url=HA_URL, token=HA_TOKEN, box=self.box)
        await save_voice_id(self.engine, "voice-fixture", {
            "backend_url": BACKEND_URL, "token": TOKEN, "device_id": DEVICE}, self.box)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind) VALUES (:key, 'Voice Fixture', 'adult')
                ON CONFLICT DO NOTHING
            """), {"key": self.person})
        self.home, self.backend = Home(), SpeakerStore()
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.secret_box = self.box
        self.app.state.settings = Settings(api_key="voice-fixture", primary=Backend(
            url="http://model.test/v1", model="fixture"))
        self.app.state.voice_id_transport = self.home.transport()
        self.app.state.voice_id_backend_transport = self.backend.transport()
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": "voice-fixture", "role": "admin"}

    async def clean(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": self.person})
            await connection.execute(
                text("DELETE FROM person_identities WHERE value = :value"), {"value": self.speaker})
            await connection.execute(text("DELETE FROM settings WHERE key = ANY(CAST(:keys AS text[]))"), {
                "keys": ["voice_id", "home_assistant"],
            })
            await connection.execute(
                text("DELETE FROM settings_revisions WHERE author = 'voice-fixture'"))

    async def test_enrolling_links_the_voice_and_unlink_takes_it_back(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://console.test") as api:
            started = await api.post("/admin/api/voice-id/enrollment", json={
                "person_key": self.person, "count": 2, "satellite": "assist_satellite.office"})
            self.assertEqual(started.status_code, 200, started.text)
            async with self.engine.connect() as connection:
                linked = (await connection.execute(text("""
                    SELECT value, trust FROM person_identities
                    WHERE person_key = :key AND kind = 'speaker_id'
                """), {"key": self.person})).mappings().first()
            self.assertEqual((linked["value"], linked["trust"]), (self.speaker, "recognized"))
            self.assertNotIn(TOKEN, started.text)

            deleted = await api.delete(f"/admin/api/voice-id/speakers/{self.speaker}?unlink=1")
            self.assertEqual(deleted.json(), {"deleted": self.speaker})
            async with self.engine.connect() as connection:
                left = await connection.scalar(text("""
                    SELECT count(*) FROM person_identities
                    WHERE person_key = :key AND kind = 'speaker_id'
                """), {"key": self.person})
            self.assertEqual(left, 0)
