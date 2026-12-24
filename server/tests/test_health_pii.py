"""HG-08 PII mapping for external model endpoints (Dr. Bot piiMapping port)."""
from __future__ import annotations
import asyncio, json, os, re, unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from biflok import bridge
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.health import chat, notes, pii, routines, store as health_store
from biflok.hive import bee_console
from biflok.identity import Principal
from biflok.settings_store import SecretBox
from biflok.tools.execution import Approvals
from biflok.tools.health import health_tools
from biflok.tools.media import Account
from biflok.tools.registry import Registry
from fixtures.fake_healthhub import FakeHealthHub
BASE, TOKEN = "https://health.example", "healthhub-fixture-token"
PRINCIPAL = Principal("alice", "verified", "test", kind="adult")
NOW = datetime(2026, 2, 5, 12, 0, tzinfo=UTC)
BEE = {"id": "", "prompt": "BEE PROMPT", "pack": None, "model_role": "primary", "budget": None,
       "tool_grants": ["health.*", "pantry.*", "web_search", "web.fetch", "weather",
                       "recipes.scale", "calendar.*"]}
# Names no profile holds come from the deployment.
os.environ[pii.NAMES_ENV] = "Mila, Hugo, Oskar, Freja"
requires_database = unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires test db")
class EndpointAndMappingTests(unittest.TestCase):
    def test_local_and_external_endpoint_classification(self):
        from biflok.model_settings import is_local_endpoint
        for url in ("http://localhost:8000/v1", "http://127.0.0.1/v1", "http://[::1]:8000/v1",
                    "http://10.1.2.3/v1", "http://172.16.0.1/v1", "http://172.31.255.254/v1",
                    "http://192.168.0.10/v1", "http://169.254.1.1/v1", "http://0.0.0.0/v1",
                    "http://printer.local/v1", "http://foo.localhost/v1", "http://[fd00::1]/v1",
                    "http://[::ffff:10.0.0.1]/v1", "localhost:8000"):
            self.assertTrue(is_local_endpoint(url), url)
        for url in ("https://api.openai.com/v1", "https://8.8.8.8/v1", "http://172.32.0.1/v1",
                    "http://192.169.0.1/v1", "http://model.test/v1", "https://[2606:4700::1111]/v1",
                    "http://192.0.2.1/v1", "http://198.51.100.1/v1", "http://203.0.113.1/v1",
                    "http://255.255.255.255/v1", "http://[2001:db8::1]/v1",
                    "", "not a url", "http://", "http://999.999.999.999/v1"):
            self.assertFalse(is_local_endpoint(url), url)
    def test_requires_mapping_checks_primary_and_fallback(self):
        local = Backend(url="http://127.0.0.1:8000/v1", model="m")
        remote = Backend(url="https://model.example/v1", model="m")
        assert pii.requires_mapping(Settings(api_key="x", primary=local)) is False
        assert pii.requires_mapping(Settings(api_key="x", primary=local, fallback=local)) is False
        assert pii.requires_mapping(Settings(api_key="x", primary=local, fallback=remote)) is True
        assert pii.requires_mapping(Settings(api_key="x", primary=remote, fallback=local)) is True
        assert pii.requires_mapping(None) is True
    def test_export_categories_placeholders_and_roundtrip(self):
        mapping = pii.mapping_from_context({
            "profile": {"display_name": "Alice Test", "matrix_user_id": "@a:test",
                        "birthdate": "1988-04-12"},
            "partner": {"display_name": "Bob Test", "matrix_user_id": "@b:test"}})
        text = ("Alice Test (ALICE) @a:test bob@example.com lærke@example.dk @søren:example.dk "
                "søren@example.dk +45 12 34 56 78 1988-04-12 "
                "Mila Oskar Freja Hugo my name is Søren Ågesen born 12 April 1988")
        mapped = mapping.apply(text)
        for raw in ("Alice Test", "ALICE", "@a:test", "bob@example.com", "lærke@example.dk",
                    "@søren:example.dk", "søren@example.dk", "12 34 56 78", "1988-04-12",
                    "Mila", "Oskar", "Freja", "Hugo", "Søren Ågesen", "12 April 1988"):
            self.assertNotIn(raw, mapped)
        self.assertRegex(mapped, r"\[PERSON_\d+\].*\[CONTACT_\d+\].*\[DATE_\d+\]")
        self.assertEqual(mapped.count("[PERSON_1]"), 1)  # ALICE shares Alice's token
        self.assertIn("[PERSON_2]", mapped)  # full name is a distinct value
        seed = "Mila wrote to mila about @mila:test and mila@example.com on 1990-01-02"
        once = mapping.apply(seed)
        assert mapping.apply(once) == once and "@mila:test" not in once and "mila@example.com" not in once
        assert mapping.restore(once) == (
            "Mila wrote to Mila about @mila:test and mila@example.com on 1990-01-02")
        assert "Alice Test" in mapping.restore(mapped) and "@a:test" in mapping.restore(mapped)
    def test_stable_distinct_longest_first_and_collision_safe(self):
        mapping = pii.mapping_from_context({"profile": {"display_name": "Alice Test"}})
        first = mapping.apply("Alice Test met Alice")
        self.assertEqual(first, "[PERSON_1] met [PERSON_2]")
        assert mapping.apply(first + " and Alice Test") == first + " and [PERSON_1]"
        fresh = pii.PiiMapping()
        mapped = fresh.apply("[PERSON_1] Mila [PERSON_1]")
        self.assertEqual(mapped, "[PERSON_1] [PERSON_2] [PERSON_1]")
        assert fresh.apply(mapped) == mapped
        assert fresh.restore(mapped) == "[PERSON_1] Mila [PERSON_1]"
        odd = pii.PiiMapping.from_dict({"[PERSON_1]": "A", "[PERSON_10]": "J"})
        assert odd.restore("[PERSON_10] [PERSON_1] [PERSON_99]") == "J A [PERSON_99]"
        assert odd.to_dict() == {"[PERSON_1]": "A", "[PERSON_10]": "J"}
    def test_phone_birthdate_and_ordinary_date_contexts(self):
        mapping = pii.mapping_from_context()
        text = ("Call 12 34 56 78 / +45 12 34 56 78 / +1 (555) 123-4567; "
                "born 1988-04-12; today is 2026-12-22; kcal 1900; weight 79.4; "
                "order 12345678 date 20261222 id 4512345678")
        mapped = mapping.apply(text)
        for raw in ("12 34 56 78", "+45 12 34 56 78", "+1 (555) 123-4567", "1988-04-12"):
            self.assertNotIn(raw, mapped)
        self.assertIn("2026-12-22", mapped)  # ordinary dates stay usable by the model
        self.assertIn("1900", mapped) and self.assertIn("79.4", mapped)
        for raw in ("12345678", "20261222", "4512345678"):
            self.assertIn(raw, mapped)
        assert mapping.restore(mapped) == text
    def test_names_titles_months_and_short_tokens(self):
        mapping = pii.mapping_from_context({"profile": {"display_name": "Dr. Smith"}})
        mapped = mapping.apply("Dr. Smith met Dr. Jones; Smith called in May 2026")
        self.assertNotIn("Dr. Smith", mapped) and self.assertNotIn("Smith", mapped)
        self.assertIn("in May 2026", mapped)
        assert all(value not in {"Dr", "Dr."} for value in mapping.to_dict().values())
        assert "Dr." in mapping.apply("Dr. called")  # title alone is not PII
        assert mapping.restore(mapped) == "Dr. Smith met Dr. Jones; Smith called in May 2026"
        month = pii.mapping_from_context(names=["May", "Al", "Bo"])
        assert month.apply("in May 2026 Al Bo") == "in May 2026 Al Bo"
        intro = pii.PiiMapping()
        spoken = intro.apply("my name is Dr. Smith")
        assert "Dr. Smith" not in spoken and intro.restore(spoken) == "my name is Dr. Smith"
    def test_stream_restorer_handles_split_tokens_and_unknowns(self):
        mapping = pii.PiiMapping.from_dict({
            "[PERSON_1]": "Mila", "[CONTACT_1]": "mila@example.com", "[PERSON_10]": "Al"})
        chunks = ["Hej [PER", "SON_1], mail [CONT", "ACT_1] og [PERSON_99", "] slut"]
        assert "".join(mapping.restore_stream(chunks)) == (
            "Hej Mila, mail mila@example.com og [PERSON_99] slut")
        assert "".join(mapping.restore_stream(["[PERSON_10]", " [PERSON_1]"])) == "Al Mila"
    def test_payload_and_completion_restore_keep_json_and_escaping(self):
        mapping = pii.PiiMapping.from_dict({
            "[PERSON_1]": 'Mila "M" Ø', "[CONTACT_1]": "mila@example.com"})
        payload = {"messages": [
            {"role": "system", "content": "To [PERSON_1] at [CONTACT_1]"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "type": "function",
             "function": {"name": "x", "arguments": json.dumps({"who": "[PERSON_1]"})}}]}]}
        mapped = pii.map_payload(payload, mapping)
        assert "Mila" not in json.dumps(mapped) and "[PERSON_1]" in json.dumps(mapped)
        completion = {"choices": [{"message": {"role": "assistant",
            "content": "Hi [PERSON_1]",
            "tool_calls": [{"id": "1", "type": "function", "function": {
                "name": "x", "arguments": json.dumps({"who": "[PERSON_1]"})}}]}}]}
        restored = pii.restore_completion(completion, mapping)
        msg = restored["choices"][0]["message"]
        assert msg["content"] == 'Hi Mila "M" Ø'
        assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {"who": 'Mila "M" Ø'}
    def test_mapped_model_call_external_maps_and_restores_local_untouched(self):
        seen = []
        async def inner(role, messages):
            seen.append((role, json.loads(json.dumps(messages))))
            return "Hello [PERSON_1]"
        mapping = pii.mapping_from_context({"profile": {"display_name": "Alice"}})
        remote = Settings(api_key="x", primary=Backend(url="https://model.example/v1", model="m"))
        local = Settings(api_key="x", primary=Backend(url="http://127.0.0.1:8000/v1", model="m"))
        messages = [{"role": "user", "content": "Alice"}]
        out = asyncio.run(pii.mapped_model_call(inner, mapping, remote)("primary", messages))
        assert out == "Hello Alice" and seen[0][1][0]["content"] == "[PERSON_1]"
        seen.clear()
        out = asyncio.run(pii.mapped_model_call(inner, mapping, local)("primary", messages))
        assert out == "Hello [PERSON_1]" and seen[0][1][0]["content"] == "Alice"
        quoted = pii.PiiMapping.from_dict({"[PERSON_1]": 'Mila "M" Ø'})
        async def json_inner(role, messages):
            return '{"name": "[PERSON_1]", "n": 3, "tags": ["[PERSON_1]"]}'
        raw = asyncio.run(pii.mapped_model_call(json_inner, quoted, remote)("primary", messages))
        assert json.loads(raw) == {"name": 'Mila "M" Ø', "n": 3, "tags": ['Mila "M" Ø']}
        async def plain_inner(role, messages):
            return "Hi [PERSON_1]"
        assert asyncio.run(pii.mapped_model_call(plain_inner, quoted, remote)(
            "primary", messages)) == 'Hi Mila "M" Ø'
def text_reply(text: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}
class Model:
    def __init__(self, replies: list):
        self.replies, self.requests = list(replies), []
    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append((str(request.url), body))
        item = self.replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, httpx.Response):
            return item
        return item(body, request) if callable(item) else httpx.Response(200, json=item)
class NoteStub:
    def __init__(self): self.calls = []
    async def __call__(self, exchange, **kwargs):
        self.calls.append({"exchange": exchange, **kwargs})
        return notes.NoteResult(note="- ok", saved=True, turn_id=kwargs.get("turn_id"))
def tool_reply(name: str, arguments: dict) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [{
        "id": "call-1", "type": "function", "function": {
            "name": name, "arguments": json.dumps(arguments)}}]}}]}
def make_state(model: Model, *, url: str = "https://model.example/v1", fallback: Backend | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        db=None, settings=Settings(api_key="fixture", primary=Backend(url=url, model="fixture"),
                                   fallback=fallback),
        client=httpx.AsyncClient(transport=httpx.MockTransport(model)),
        bridge=bridge.BridgeCache(), approvals=Approvals(b"\x00" * 32), secret_box=None,
        configured_tools=[], tool_rounds=4, model_overrides=None, model_role_endpoints={})
class ChatPiiTests(unittest.IsolatedAsyncioTestCase):
    async def run_turn(self, model, *, state=None, text="Email alice@example.com about Alice Test",
                       fake=None, handler=None):
        fake = fake or FakeHealthHub()
        state = state or make_state(model)
        async def opener():
            return Account(BASE, TOKEN, None)
        transport = httpx.MockTransport(handler or fake.handler)
        with patch.object(bee_console, "_registry", lambda state, turn: Registry(health_tools(
                None, None, PRINCIPAL, open_account=opener, transport=transport, writes=True))):
            try:
                result = await chat.turn(PRINCIPAL, text, state=state, now=NOW,
                                         open_account=opener, transport=transport)
            finally:
                await state.client.aclose()
        return result, fake
    async def test_external_endpoint_maps_outbound_restores_reply_save_and_note(self):
        def reply(body, _request):
            content = next(m["content"] for m in body["messages"] if m["role"] == "user")
            found = re.search(r"Email (\[CONTACT_\d+\]) about (\[PERSON_\d+\])", content)
            return httpx.Response(200, json=text_reply(
                f"Sent {found.group(1)} about {found.group(2)}"))
        model, note = Model([reply]), NoteStub()
        with patch.object(notes, "take_note", note):
            result, fake = await self.run_turn(model)
        url, body = model.requests[0]
        assert url == "https://model.example/v1/chat/completions"
        dumped = json.dumps(body)
        for raw in ("Alice Test", "Bob Test", "@a:test", "@b:test", "1988-04-12", "alice@example.com"):
            self.assertNotIn(raw, dumped)
        self.assertIn("[PERSON_1]", dumped) and self.assertIn("[CONTACT_3]", dumped)
        assert result.text == "Sent alice@example.com about Alice Test"
        saved = next(c for c in fake.calls if c["method"] == "POST" and c["path"] == "/chat/turns")
        assert saved["body"]["user_text"] == "Email alice@example.com about Alice Test"
        assert saved["body"]["reply_text"] == result.text
        assert note.calls[0]["exchange"]["reply_text"] == result.text
        self.assertNotIn("[PERSON_", result.text) and self.assertNotIn("[[", result.text)
    async def test_external_chat_wraps_empty_initial_mapping_and_discovers_context_pii(self):
        blocks = {"profile": {"timezone": "Europe/Copenhagen", "coach_tone": "balanced",
                              "coach_notes": "contact secret@example.com or my name is Dr. Smith"}}
        assert len(pii.mapping_from_context(blocks)) == 0
        fake = FakeHealthHub()
        def handler(request):
            if request.method == "GET" and request.url.path.endswith("/context"):
                return httpx.Response(200, json={"blocks": blocks, "date": "2026-02-05",
                    "generated_at": "2026-02-01T09:00:00+00:00", "person": "@a:test"})
            return fake.handler(request)
        def reply(body, _request):
            content = next(m["content"] for m in body["messages"] if m["role"] == "user")
            found = re.search(r"contact (\[CONTACT_\d+\]) or my name is (\[PERSON_\d+\])",
                              content)
            self.assertIsNotNone(found)
            return httpx.Response(200, json=text_reply(f"Reach {found.group(1)} / {found.group(2)}"))
        model = Model([reply])
        with patch.object(notes, "take_note", NoteStub()):
            result, _ = await self.run_turn(model, text="hi", fake=fake, handler=handler)
        dumped = json.dumps(model.requests[0][1])
        self.assertNotIn("secret@example.com", dumped)
        self.assertNotIn("Dr. Smith", dumped)
        self.assertIn("[CONTACT_", dumped) and self.assertIn("[PERSON_", dumped)
        assert result.text == "Reach secret@example.com / Dr. Smith"
    async def test_local_endpoint_left_raw_and_not_restored(self):
        model = Model([text_reply("Local [PERSON_1] Alice Test")])
        with patch.object(notes, "take_note", NoteStub()):
            result, fake = await self.run_turn(model, state=make_state(
                model, url="http://127.0.0.1:8000/v1"))
        dumped = json.dumps(model.requests[0][1])
        for raw in ("Alice Test", "alice@example.com", "@a:test", "1988-04-12"):
            self.assertIn(raw, dumped)
        assert result.text == "Local [PERSON_1] Alice Test"
        saved = next(c for c in fake.calls if c["method"] == "POST" and c["path"] == "/chat/turns")
        assert saved["body"]["reply_text"] == result.text
    async def test_local_primary_external_fallback_maps_only_the_fallback_call(self):
        def fallback(body, _request):
            content = next(m["content"] for m in body["messages"] if m["role"] == "user")
            token = re.search(r"about (\[PERSON_\d+\])", content).group(1)
            return httpx.Response(200, json=text_reply(f"Fallback for {token}"))
        model = Model([httpx.Response(503, json={"error": {"message": "down"}}), fallback])
        state = make_state(model, url="http://127.0.0.1:8000/v1",
                           fallback=Backend(url="https://fallback.example/v1", model="fb"))
        with patch.object(notes, "take_note", NoteStub()):
            result, _ = await self.run_turn(model, state=state)
        assert len(model.requests) == 2
        assert model.requests[0][0].startswith("http://127.0.0.1:8000/")
        assert "Alice Test" in json.dumps(model.requests[0][1])
        assert model.requests[1][0].startswith("https://fallback.example/")
        self.assertNotIn("Alice Test", json.dumps(model.requests[1][1]))
        assert result.text == "Fallback for Alice Test"
    async def test_tool_arguments_restored_before_execution_and_results_remapped(self):
        holder = {}
        def call(body, _request):
            content = next(m["content"] for m in body["messages"] if m["role"] == "user")
            holder["token"] = re.search(r"about (\[PERSON_\d+\])", content).group(1)
            return httpx.Response(200, json=tool_reply("health.food_log", {
                "day": "2026-02-05", "meal": "dinner",
                "items": f"{holder['token']} Alice alice@example.com", "kcal": 500}))
        def done(body, _request):
            dumped = json.dumps(body)
            self.assertNotIn("Alice Test", dumped)
            self.assertNotIn("alice@example.com", dumped)
            return httpx.Response(200, json=text_reply(f"Logged for {holder['token']}"))
        model = Model([call, done])
        with patch.object(notes, "take_note", NoteStub()):
            result, fake = await self.run_turn(model)
        food = next(c for c in fake.calls if c["method"] == "POST" and c["path"] == "/food-log")
        assert food["body"]["items"] == "Alice Test Alice alice@example.com"
        assert result.text == "Logged for Alice Test" and len(model.requests) == 2
    async def test_sse_stream_delivers_restored_text_and_no_placeholder(self):
        def reply(body, _request):
            content = next(m["content"] for m in body["messages"] if m["role"] == "user")
            found = re.search(r"Talking to: (\[PERSON_\d+\]) \((?P<c>\[CONTACT_\d+\])\)", content)
            return httpx.Response(200, json=text_reply(
                f"For {found.group(1)} at {found.group('c')}"))
        model, fake = Model([reply]), FakeHealthHub()
        state = make_state(model)
        async def opener():
            return Account(BASE, TOKEN, None)
        transport = httpx.MockTransport(fake.handler)
        with patch.object(bee_console, "_registry", lambda state, turn: Registry(health_tools(
                None, None, PRINCIPAL, open_account=opener, transport=transport, writes=True))), \
                patch.object(notes, "take_note", NoteStub()):
            events = [e async for e in chat.stream_turn(
                PRINCIPAL, "hi", state=state, open_account=opener, transport=transport)]
        await state.client.aclose()
        body = "".join(events)
        assert "event: delta" in body and "For Alice Test at @a:test" in body
        assert "[PERSON_" not in body and "[CONTACT_" not in body
@requires_database
class RoutinePiiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._registered = routines.handler_for("morning") is None
        if self._registered: routines.register_handler("morning", routines.morning)
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"hg08-{uuid4().hex[:8]}"
        self.fake, self.box = FakeHealthHub(), SecretBox(Fernet.generate_key().decode())
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:k, 'Alice', 'adult', 'Europe/Copenhagen')"), {"k": self.person})
            self.account_id = int(await connection.scalar(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'HH', CAST(:cfg AS jsonb), :sec) RETURNING id"),
                {"p": self.person, "cfg": json.dumps({"url": "https://health.example"}),
                 "sec": self.box.encrypt(TOKEN)}))
            self.turns = await connection.scalar(text("SELECT coalesce(max(id),0) FROM turns"))
        self.addAsyncCleanup(self.cleanup)
        await health_store.ensure_profile(self.engine, self.person)
        await health_store.set_connection(self.engine, self.person,
                                          healthhub_account_id=self.account_id,
                                          healthhub_subject="@a:test")
    async def cleanup(self):
        if self._registered: routines.unregister_handler("morning")
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner=:p"), {"p": self.person})
            await connection.execute(text("DELETE FROM turns WHERE id > :m"), {"m": self.turns})
            await connection.execute(text("DELETE FROM people WHERE key=:p"), {"p": self.person})
    def state(self, model: Model, *, url: str = "https://model.example/v1"):
        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        self.addAsyncCleanup(client.aclose)
        return SimpleNamespace(
            db=self.engine, settings=Settings(api_key="fixture",
                                               primary=Backend(url=url, model="fixture")),
            client=client, bridge=bridge.BridgeCache(), approvals=Approvals(b"\x00" * 32),
            secret_box=self.box, configured_tools=[], model_overrides=None,
            model_role_endpoints={}, health_transport=httpx.MockTransport(self.fake.handler),
            health_bee=dict(BEE))
    async def test_morning_external_maps_context_and_saves_restored_report_and_dm(self):
        def reply(body, _request):
            content = next(m["content"] for m in body["messages"] if m["role"] == "user")
            found = re.search(r"Talking to: (\[PERSON_\d+\]) \((?P<c>\[CONTACT_\d+\])\)", content)
            return httpx.Response(200, json=text_reply(
                f"Hi {found.group(1)} at {found.group('c')}"))
        model = Model([reply])
        state = self.state(model)
        result = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21@fallback"}, state=state,
            now=datetime(2026, 12, 21, 8, 0, tzinfo=UTC))
        expected = "Hi Alice Test at @a:test"
        assert result["status"] == "ok" and result["message_md"] == expected
        dumped = json.dumps(model.requests[0][1])
        for raw in ("Alice Test", "Bob Test", "@a:test", "1988-04-12"):
            self.assertNotIn(raw, dumped)
        self.assertIn("[PERSON_", dumped)
        reports = [c for c in self.fake.calls if (c["method"], c["path"]) == ("POST", "/reports")]
        assert reports and reports[0]["body"]["body_md"] == expected
        message = await self.scalar("SELECT message FROM jobs WHERE owner=:p", p=self.person)
        assert expected in message and "[PERSON_" not in message
    async def test_run_instruction_external_vs_local(self):
        def reply(body, _request):
            content = next(m["content"] for m in body["messages"] if m["role"] == "user")
            tokens = re.findall(r"\[(?:PERSON|CONTACT)_\d+\]", content)
            return httpx.Response(200, json=text_reply("Reach " + " ".join(tokens[:2])))
        remote = Model([reply])
        result = await routines.run_instruction(
            self.state(remote), self.person, "Routine instruction", routine="track_guard",
            bee=dict(BEE), user_context="Contact Alice at alice@example.com and @a:test.")
        assert "Alice" in result["raw"] and "alice@example.com" in result["raw"]
        dumped = json.dumps(remote.requests[0][1])
        for raw in ("alice@example.com", "@a:test"):
            self.assertNotIn(raw, dumped)
        local = Model([text_reply("Raw [PERSON_1]")])
        raw_result = await routines.run_instruction(
            self.state(local, url="http://127.0.0.1:8000/v1"), self.person, "Routine instruction",
            routine="track_guard", bee=dict(BEE),
            user_context="Contact Alice at alice@example.com and @a:test.")
        assert raw_result["raw"] == "Raw [PERSON_1]"
        assert "alice@example.com" in json.dumps(local.requests[0][1])
    async def scalar(self, statement, **params):
        async with self.engine.connect() as connection:
            return await connection.scalar(text(statement), params)


def test_vitals_dates_and_times_are_not_mistaken_for_phone_numbers():
    from biflok.health.pii import PiiMapping
    for text in ("hr 61 63 60 58", "vægt sidste uger: 82 81 80 79 kg", "Målt 22.12.26 08.30",
                 "logged 2026-12-22 07 45", "bp 120 80 72 65"):
        assert PiiMapping().apply(text) == text


def test_phone_after_a_phone_word_cpr_and_doctor_names_are_mapped():
    from biflok.health.pii import PiiMapping
    for text in ("ring på tlf 12 34 56 78", "phone: 12345678", "tlf 1234 5678",
                 "mobil 12-34-56-78", "CPR 010185-1234"):
        mapping = PiiMapping()
        mapped = mapping.apply(text)
        assert "[CONTACT_1]" in mapped and not any(ch.isdigit() for ch in mapped.replace("[CONTACT_1]", ""))
        assert mapping.restore(mapped) == text
    mapping = PiiMapping()
    assert "Mette" not in mapping.apply("doctor Mette Frederiksen sagde")


def test_phone_a_few_words_after_the_phone_word_and_no_bare_45_prefix():
    from biflok.health.pii import PiiMapping
    for text in ("ring til mig på 12 34 56 78", "phone 12.34.56.78", "cpr 0101851234"):
        mapping = PiiMapping()
        mapped = mapping.apply(text)
        assert "[CONTACT_1]" in mapped and mapping.restore(mapped) == text
    for text in ("pulse 45 61 63 60 58 bpm", "Kl. 08.30 og 12.45", "steps 00 12 34 56"):
        assert PiiMapping().apply(text) == text
