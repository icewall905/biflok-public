"""HB-23c console documents, entries, chat SSE: upload/list/delete, proxy, scoping."""
from __future__ import annotations

import json
import os
import unittest
from contextlib import asynccontextmanager
from datetime import date, timedelta
from unittest import mock
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, bridge
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.health import chat as health_chat, knowledge, models, notes, store
from biflok.health.principles import BUILTIN_IDS
from biflok.hive import bee_console
from biflok.settings_store import SecretBox
from biflok.tools.execution import Approvals
from biflok.tools.registry import Registry
from fixtures.fake_healthhub import FakeHealthHub

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
BASE = "/admin/api/health"
TOKEN = "healthhub-fixture-token"
SECRET = "sk-" + "a" * 24
IMAGE = "data:image/png;base64,iVBORw0KGgo="


def sse(text_value: str) -> list[tuple[str, dict]]:
    events = []
    for block in text_value.strip().split("\n\n"):
        lines = block.split("\n")
        assert len(lines) == 2 and lines[0].startswith("event: ")
        assert lines[1].startswith("data: ")
        events.append((lines[0][7:], json.loads(lines[1][6:])))
    return events


@requires_database
class DocumentsEntriesChatCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="health-2c-fixture", primary=Backend(url="http://model.test/v1", model="x"))
        self.box = SecretBox(Fernet.generate_key().decode())
        self.app.state.secret_box = self.box
        self.fake = FakeHealthHub()
        self.app.state.health_transport = httpx.MockTransport(self.fake.handler)
        self.person, self.other = (f"hb23c-{uuid4().hex[:8]}" for _ in range(2))
        self.users = [f"hb23c-u-{uuid4().hex[:8]}" for _ in range(3)]
        async with self.engine.begin() as c:
            for key in (self.person, self.other):
                await c.execute(text("INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:k, '2c fixture', 'adult', 'Europe/Copenhagen')"), {"k": key})
            for key, username in ((self.person, self.users[0]), (self.other, self.users[1]),
                                  (self.person, self.users[2])):
                await c.execute(text("INSERT INTO person_identities (person_key, kind, value, trust) "
                    "VALUES (:k, 'console_user', :u, 'verified')"), {"k": key, "u": username})
            self.had_builtins = [r[0] for r in await c.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(BUILTIN_IDS)})]
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        async with self.engine.begin() as c:
            keys = [self.person, self.other]
            await c.execute(text("DELETE FROM jobs WHERE owner = ANY(CAST(:k AS text[]))"), {"k": keys})
            await c.execute(text("DELETE FROM health_documents WHERE title LIKE 'hb23c-%'"))
            await c.execute(text("DELETE FROM people WHERE key = ANY(CAST(:k AS text[]))"), {"k": keys})
            await c.execute(text("DELETE FROM health_principles WHERE kind = 'builtin' AND "
                "id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(BUILTIN_IDS), "kept": self.had_builtins})
        self.app.dependency_overrides.clear()

    @asynccontextmanager
    async def signed(self, username=None, role="viewer"):
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": username or self.users[0], "role": role}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://console.test") as api:
            yield api

    async def add_account(self, person=None):
        async with self.engine.begin() as c:
            await c.execute(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'Test', CAST(:cfg AS jsonb), :s)"),
                {"p": person or self.person, "cfg": json.dumps({"url": "https://health.example"}),
                 "s": self.box.encrypt(TOKEN)})

    async def link_partner(self):
        for key, partner in ((self.person, self.other), (self.other, self.person)):
            profile = await store.ensure_profile(self.engine, key)
            await store.update_profile(self.engine, key, models.ProfileUpdate(
                version=profile.version, partner_person_key=partner))

    async def doc_ids(self, api=None):
        if api is None:
            return {d.id for d in await store.list_documents(self.engine, self.person)}
        return {d["id"] for d in (await api.get(f"{BASE}/documents")).json()}

    async def test_documents_list_scope_partner_household_and_delete(self):
        await self.link_partner()
        create = lambda person, title, visibility="private": store.create_document(
            self.engine, person, title=title, mime="text/plain", text_content="secret body " + title,
            visibility=visibility)
        own_private = await create(self.person, "hb23c-own-private")
        own_shared = await create(self.person, "hb23c-own-shared", "partner")
        other_private = await create(self.other, "hb23c-other-private")
        other_shared = await create(self.other, "hb23c-other-shared", "partner")
        household = await store.create_document(
            self.engine, None, title="hb23c-household", mime="text/plain",
            text_content="household", visibility="household")
        corpus_private = await store.create_document(
            self.engine, None, title="hb23c-corpus-private", mime="text/plain",
            text_content="hidden", visibility="private")
        async with self.signed() as api:
            rows = (await api.get(f"{BASE}/documents")).json()
            assert {d["id"] for d in rows} == {own_private.id, own_shared.id, other_shared.id,
                                               household.id}
            created = [d["created_at"] for d in rows]
            assert created == sorted(created, reverse=True)
            assert all("text" not in d for d in rows)
            assert {"id", "person_key", "title", "mime", "bytes", "visibility", "status",
                    "error", "chunk_count", "source", "created_at", "updated_at"} <= set(rows[0])
            assert (await api.get(f"{BASE}/documents",
                                  params={"person": self.other})).status_code == 403
            deleted = await api.delete(f"{BASE}/documents/{own_private.id}")
            assert deleted.status_code == 200 and deleted.json() == {"deleted": own_private.id}
            assert own_private.id not in await self.doc_ids(api)
            assert (await api.delete(f"{BASE}/documents/{own_private.id}")).status_code == 404
            for doc_id, status in ((other_private.id, 404), (household.id, 404),
                                   (corpus_private.id, 404), (999999999, 404),
                                   (other_shared.id, 403)):
                refused = await api.delete(f"{BASE}/documents/{doc_id}")
                assert refused.status_code == status, (doc_id, refused.text)
                assert TOKEN not in refused.text
            assert household.id in await self.doc_ids(api)
        async with self.signed(self.users[1]) as api:
            partner_ids = await self.doc_ids(api)
            assert partner_ids == {own_shared.id, other_private.id, other_shared.id,
                                   household.id}
            assert own_private.id not in partner_ids
            refused = await api.delete(f"{BASE}/documents/{own_shared.id}")
            assert refused.status_code == 403 and "read-only" in refused.text
        async with self.signed(self.users[2], "admin") as api:
            admin_ids = {d["id"] for d in (await api.get(
                f"{BASE}/documents", params={"person": self.other})).json()}
            assert admin_ids == {own_shared.id, other_private.id, other_shared.id,
                                 household.id}

    async def test_documents_upload_extraction_size_secret_and_mime(self):
        async with self.signed() as api:
            made = await api.post(f"{BASE}/documents",
                data={"title": "hb23c-guide", "visibility": "partner"},
                files={"file": ("guide.md", b"# Guide\n\nOlive oil", "text/markdown")})
            assert made.status_code == 200, made.text
            doc = made.json()
            assert doc["status"] == "pending" and doc["mime"] == "text/markdown"
            assert doc["bytes"] == len(b"# Guide\n\nOlive oil") and doc["source"] == "upload"
            assert doc["visibility"] == "partner" and doc["person_key"] == self.person
            assert doc["error"] is None and doc["chunk_count"] == 0 and "text" not in doc
            stored = next(d for d in await store.list_documents(self.engine, self.person)
                          if d.id == doc["id"])
            assert stored.text == "# Guide\n\nOlive oil"
            fallback = await api.post(f"{BASE}/documents", data={"title": "hb23c-notes"},
                files={"file": ("notes.txt", b"Plain text", "application/octet-stream")})
            assert fallback.status_code == 200, fallback.text
            assert fallback.json()["mime"] == "text/plain"
            assert fallback.json()["visibility"] == "private"
            broken = await api.post(f"{BASE}/documents", data={"title": "hb23c-broken"},
                files={"file": ("bad.pdf", b"%PDF-1.4 private notes", "application/pdf")})
            assert broken.status_code == 200, broken.text
            assert broken.json()["status"] == "failed"
            assert broken.json()["error"] == knowledge.ERROR_UNREADABLE_PDF
            before = len(await store.list_documents(self.engine, self.person))
            for payload, expected in (
                ({"files": {"file": ("a.bin", b"x", "image/png")}, "data": {"title": "hb23c-x"}}, 415),
                ({"files": {"file": ("empty.txt", b"", "text/plain")}, "data": {"title": "hb23c-x"}}, 422),
                ({"files": {"file": ("a.txt", b"ok", "text/plain")}, "data": {"title": "   "}}, 422),
                ({"files": {"file": ("a.txt", b"ok", "text/plain")}, "data": {"title": "x" * 201}}, 422),
                ({"files": {"file": ("a.txt", b"ok", "text/plain")},
                  "data": {"title": "hb23c-x", "visibility": "public"}}, 422),
                ({"files": {"file": ("a.txt", b"ok", "text/plain")},
                  "data": {"title": "hb23c secret " + SECRET}}, 422),
                ({"files": {"file": ("a.txt", f"key {SECRET}".encode(), "text/plain")},
                  "data": {"title": "hb23c-x"}}, 422),
                ({"files": {"file": ("big.txt", b"a" * (models.MAX_DOCUMENT_BYTES + 1),
                                     "text/plain")}, "data": {"title": "hb23c-big"}}, 413),
                ({"data": {"title": "hb23c-x"}}, 422),
            ):
                failed = await api.post(f"{BASE}/documents", **payload)
                assert failed.status_code == expected, (expected, failed.text)
                assert SECRET not in failed.text and TOKEN not in failed.text
            after = len(await store.list_documents(self.engine, self.person))
            assert after == before

    async def test_entries_proxy_kinds_idempotency_and_errors(self):
        await self.add_account()
        async with self.signed() as api:
            bp = await api.post(f"{BASE}/entries/bp", headers={"Idempotency-Key": "entry-key-1"},
                data={"measured_at": "2026-02-02T07:00:00+00:00", "systolic": "120",
                      "diastolic": "80", "pulse": "60", "junk": "ignored"})
            assert bp.status_code == 200, bp.text
            assert bp.json()["systolic"] == 120 and TOKEN not in bp.text
            call = self.fake.calls[-1]
            assert (call["method"], call["path"]) == ("POST", "/ingest/manual/bp")
            assert call["body"] == {"measured_at": "2026-02-02T07:00:00+00:00", "systolic": 120,
                                    "diastolic": 80, "pulse": 60}
            assert call["idempotency_key"] == "entry-key-1" and "person" not in call["query"]
            generated = await api.post(f"{BASE}/entries/bp", data={
                "measured_at": "2026-02-02T07:00:00+00:00", "systolic": "118", "diastolic": "78",
                "pulse": ""})
            assert generated.status_code == 200, generated.text
            assert self.fake.calls[-1]["idempotency_key"]
            assert "pulse" not in self.fake.calls[-1]["body"]
            body_comp = await api.post(f"{BASE}/entries/body-comp", data={
                "date": "2026-02-02", "body_fat_pct": "20.5", "muscle_mass_kg": "30"})
            assert body_comp.status_code == 200, body_comp.text
            assert self.fake.calls[-1]["path"] == "/ingest/manual/body-comp"
            assert self.fake.calls[-1]["body"] == {"date": "2026-02-02", "body_fat_pct": 20.5,
                                                   "muscle_mass_kg": 30.0}
            symptom = await api.post(f"{BASE}/entries/symptom", data={
                "date": "2026-02-04", "symptom": "Headache", "severity": "2",
                "notes": "after lunch"})
            assert symptom.status_code == 200, symptom.text
            assert self.fake.calls[-1]["path"] == "/ingest/manual/symptom"
            assert self.fake.calls[-1]["body"] == {"date": "2026-02-04", "symptom": "Headache",
                                                   "severity": 2, "notes": "after lunch"}
            weight = await api.post(f"{BASE}/entries/weight", data={
                "date": "2026-02-03", "weight_kg": "67.4", "source": "manual"})
            assert weight.status_code == 200, weight.text
            assert self.fake.calls[-1]["path"] == "/weight"
            assert self.fake.calls[-1]["body"] == {"date": "2026-02-03", "weight_kg": 67.4,
                                                   "source": "manual"}
            calls_before = len(self.fake.calls)
            for path, data in (
                ("bogus", {"date": "2026-02-03", "weight_kg": "67.4"}),
                ("bp", {"measured_at": "2026-02-02T07:00:00+00:00", "systolic": "120"}),
                ("symptom", {"date": "2026-02-04", "symptom": "x", "severity": "9"}),
                ("weight", {"date": "not-a-date", "weight_kg": "67.4"}),
                ("weight", {"date": "2026-02-03", "weight_kg": "10"}),
                ("symptom", {"date": "2026-02-04", "symptom": "x " + SECRET, "severity": "2"}),
                ("symptom", {"date": "2026-02-04", "symptom": "x", "severity": "2",
                             "notes": SECRET}),
            ):
                expected = 404 if path == "bogus" else 422
                failed = await api.post(f"{BASE}/entries/{path}", data=data)
                assert failed.status_code == expected, (path, failed.text)
                assert SECRET not in failed.text and TOKEN not in failed.text
            assert len(self.fake.calls) == calls_before
        async with self.signed(self.users[1]) as api:
            unconnected = await api.post(f"{BASE}/entries/weight",
                                         data={"date": "2026-02-03", "weight_kg": "67.4"})
            assert unconnected.status_code == 409
            assert "Connect HealthHub" in unconnected.text and TOKEN not in unconnected.text
        self.app.state.secret_box = None
        async with self.signed() as api:
            sealed = await api.post(f"{BASE}/entries/bp", data={
                "measured_at": "2026-02-02T07:00:00+00:00", "systolic": "120", "diastolic": "80"})
            assert sealed.status_code == 409 and TOKEN not in sealed.text
        self.app.state.secret_box = self.box

        def broken(request):
            if request.url.path.endswith("/ingest/manual/bp"):
                return httpx.Response(400, json={"error": {"code": "invalid",
                                                           "message": "bad " + TOKEN}})
            return self.fake.handler(request)

        self.app.state.health_transport = httpx.MockTransport(broken)
        async with self.signed() as api:
            refused = await api.post(f"{BASE}/entries/bp", data={
                "measured_at": "2026-02-02T07:00:00+00:00", "systolic": "120", "diastolic": "80"})
            assert refused.status_code == 422 and TOKEN not in refused.text

    async def test_chat_sse_scope_validation_and_token_safety(self):
        captured = []

        async def fake_stream(person, text_value, images=(), **kwargs):
            captured.append({"person": person, "text": text_value, "images": list(images),
                             **kwargs})
            yield 'event: delta\ndata: {"text": "Hi"}\n\n'
            yield 'event: done\ndata: {"trace_id": 1, "silent": false}\n\n'

        async with self.signed() as api:
            with mock.patch.object(health_chat, "stream_turn", fake_stream):
                async with api.stream("POST", f"{BASE}/chat", json={
                        "text": "  Hello  ",
                        "history": [{"role": "user", "content": "CLIENT-HISTORY"}]}) as response:
                    body = "".join([part async for part in response.aiter_text()])
                assert response.status_code == 200, body
                assert response.headers["content-type"].startswith("text/event-stream")
                assert response.headers["x-accel-buffering"] == "no"
                assert "no" in response.headers["cache-control"]
                assert sse(body) == [("delta", {"text": "Hi"}),
                                     ("done", {"trace_id": 1, "silent": False})]
                assert captured[-1]["person"] == self.person and captured[-1]["text"] == "Hello"
                assert captured[-1]["images"] == [] and captured[-1]["state"] is self.app.state
                assert "history" not in captured[-1]
                assert (await api.post(f"{BASE}/chat", json={"text": "hi"},
                                       params={"person": self.other})).status_code == 403
                before = len(captured)
                for payload in ({}, {"text": "   "}, {"text": "hi", "bogus": 1},
                                {"text": "hi", "images": ["not-a-data-url"]},
                                {"text": "hi", "images": [IMAGE] * 5}):
                    refused = await api.post(f"{BASE}/chat", json=payload)
                    assert refused.status_code == 422, (payload, refused.text)
                bad_json = await api.post(f"{BASE}/chat", content=b"not json",
                                          headers={"content-type": "application/json"})
                assert bad_json.status_code == 422 and len(captured) == before
            with mock.patch.object(health_chat, "stream_turn", fake_stream):
                async with self.signed(self.users[2], "admin") as api:
                    admin = await api.post(f"{BASE}/chat", params={"person": self.other},
                                           json={"text": "Admin hi", "images": [IMAGE]})
                    assert admin.status_code == 200, admin.text
                    assert captured[-1]["person"] == self.other
                    assert captured[-1]["images"] == [IMAGE]
                    missing = await api.post(f"{BASE}/chat", params={"person": "nobody-xyz"},
                                             json={"text": "hi"})
                    assert missing.status_code == 404

        await self.add_account()

        def failing(request):
            if request.url.path.endswith("/context"):
                return httpx.Response(500, json={"error": {"message": "down " + TOKEN}})
            return self.fake.handler(request)

        self.app.state.health_transport = httpx.MockTransport(failing)
        async with self.signed() as api:
            async with api.stream("POST", f"{BASE}/chat", json={"text": "hi"}) as response:
                body = "".join([part async for part in response.aiter_text()])
            assert response.status_code == 200
            events = sse(body)
            assert events and events[-1][0] == "error"
            assert events[-1][1]["message"] == "HealthHub could not be read just now."
            assert TOKEN not in body

    async def test_chat_sse_streams_real_hale_reply_with_fake_model(self):
        requests, replies = [], [{"choices": [{"message": {
            "role": "assistant", "content": "Hello from Hale"}}]}]

        def model(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json=replies.pop(0))

        await self.add_account()
        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        self.addAsyncCleanup(client.aclose)
        state = self.app.state
        state.client, state.bridge = client, bridge.BridgeCache()
        state.approvals = Approvals(b"fixture")
        state.tool_rounds, state.model_overrides, state.model_role_endpoints = 4, None, {}

        async def note_stub(*args, **kwargs):
            return notes.NoteResult(note=None, saved=False, turn_id=kwargs.get("turn_id"))

        async with self.signed() as api:
            with mock.patch.object(bee_console, "_registry",
                                   lambda state, turn: Registry([])), \
                    mock.patch.object(health_chat.runner, "save_trace",
                                      mock.AsyncMock(return_value=1)), \
                    mock.patch.object(notes, "take_note", note_stub):
                async with api.stream("POST", f"{BASE}/chat",
                                      json={"text": "Hello"}) as response:
                    body = "".join([part async for part in response.aiter_text()])
            assert response.status_code == 200, body
            assert ("delta", {"text": "Hello from Hale"}) in sse(body)
            assert sse(body)[-1] == ("done", {"trace_id": 1, "silent": False})
            assert "Hello" in json.dumps(requests[0]["messages"]) and TOKEN not in body
            saved = next(c for c in self.fake.calls
                         if c["method"] == "POST" and c["path"] == "/chat/turns")
            assert saved["body"]["reply_text"] == "Hello from Hale"
            assert "person" not in saved["query"]


if __name__ == "__main__":
    unittest.main()
