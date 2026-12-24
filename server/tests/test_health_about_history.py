"""HG-04: about revisions, Activity diff, revert, and the Life Hub / journal / about routines."""
from __future__ import annotations
import json, os, unittest
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from pydantic import AnyHttpUrl, SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, bridge
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.health import journal, models, prompt as health_prompt, routines, store
from biflok.hive import prompts as hive_prompts
from biflok.settings_store import SecretBox
from biflok.tools.execution import Approvals
from fixtures.fake_healthhub import FakeHealthHub
from test_health_journal_migration import alembic_call

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
BEE = {"id": "", "prompt": "BEE PROMPT", "pack": None, "model_role": "primary", "budget": None,
       "tool_grants": ["health.*"]}
NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
NAMES = ("lifehub_insights", "journal_summary", "about_reflection")
HANDLERS = {"lifehub_insights": routines.lifehub_insights,
            "journal_summary": routines.journal_summary,
            "about_reflection": routines.about_reflection}


class Model:
    def __init__(self, texts: list[str]) -> None:
        self.requests: list[dict] = []
        self.texts = list(texts)
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        body = self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant",
                                                                   "content": body}}]})


def reflection(about: str, update: bool = True) -> str:
    return json.dumps({"update": update, "about": about, "reason": "New walking habit",
                       "changes": ["Training and recovery"]})


class Helpers(unittest.TestCase):
    def test_partner_weight_diff_and_contract(self):
        names = ["Bob", "Bob Builder"]
        assert routines.mentions_partner_weight("Bob weighs 90 kg now.", names)
        assert routines.mentions_partner_weight("Her partner's weight went up.", [])
        assert routines.mentions_partner_weight("Bob likes walks. She weighs in on Mondays.", names)
        tess = ["hg4-p-x", "Tess Hansen", "Tess"]
        for phrase in ("Tess lost 3kg.", "Tess er nu 62 kilo.", "Tess tabte 4 kilo.",
                       "Tess: vægten er 60.", "Tessa vejede 70.", "Tess weighed in at 61.",
                       "Her partner is at 80kg.", "You and Tess. She is 60 kg now.",
                       "Tess has a BMI of 22.", "Hendes kæreste vejer 70."):
            assert routines.mentions_partner_weight(phrase, tess), phrase
        for phrase in ("I weigh 80 kg.", "Tess cooked dinner.",
                       "Tess cooked dinner. We went for a walk. I weigh 80 kg.",
                       "Tess and I ran 10 kilometers on Sunday.", "Tess og jeg gik ned ad vejen i går."):
            assert not routines.mentions_partner_weight(phrase, tess), phrase
        diff = journal.about_diff("Who they are.\nLikes tea.", "Who they are.\nLikes coffee.", 3)
        assert "--- about rev 2" in diff and "-Likes tea." in diff and "+Likes coffee." in diff
        parsed = routines._model_json("```json\n" + reflection("x") + "\n```", routines.AboutReflection)
        assert parsed.update and parsed.about == "x"
        with self.assertRaises(ValueError):
            routines._model_json("not json", routines.AboutReflection)
        assert routines._items("none", split=True) == []
        assert routines._items("headache, fatigue", split=True) == ["headache", "fatigue"]
        for name in NAMES:
            assert routines.handler_for(name) is None or routines.handler_for(name).__name__ == name
            assert name not in routines.UNSUPPORTED_CONTEXT_RUNS
        routines.validate_allowlists()


@requires_database
class AboutHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url()); self.addAsyncCleanup(self.engine.dispose)
        tag = uuid4().hex[:8]
        self.person, self.partner, self.user = f"hg4-{tag}", f"hg4-p-{tag}", f"hg4-u-{tag}"
        self.fake, self.box = FakeHealthHub(), SecretBox(Fernet.generate_key().decode())
        self.registered = [n for n in NAMES if routines.handler_for(n) is None]
        for name in self.registered:
            routines.register_handler(name, HANDLERS[name])
        async with self.engine.begin() as connection:
            for key, name in ((self.person, "Alice"), (self.partner, "Bob Partner")):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:k, :n, 'adult', 'Europe/Copenhagen')"), {"k": key, "n": name})
            await connection.execute(text(
                "INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:k, 'console_user', :u, 'verified')"), {"k": self.person, "u": self.user})
            self.account = int(await connection.scalar(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'HH', CAST(:cfg AS jsonb), :s) RETURNING id"),
                {"p": self.person, "cfg": json.dumps({"url": "https://health.example"}),
                 "s": self.box.encrypt("healthhub-fixture-token")}))
            self.had_stub = await connection.scalar(text(
                "SELECT count(*) FROM health_principles WHERE id = 'mediterranean'")) or 0
        self.addAsyncCleanup(self.cleanup)
        await store.ensure_profile(self.engine, self.person)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE health_profiles SET partner_person_key = :b WHERE person_key = :a"),
                {"a": self.person, "b": self.partner})

    async def cleanup(self):
        for name in self.registered:
            routines.unregister_handler(name)
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner = ANY(CAST(:k AS text[]))"),
                                     {"k": [self.person, self.partner]})
            await connection.execute(text("DELETE FROM people WHERE key = ANY(CAST(:k AS text[]))"),
                                     {"k": [self.person, self.partner]})
            if not self.had_stub:
                await connection.execute(text("DELETE FROM health_principles WHERE id='mediterranean'"))
        hive_prompts.invalidate()

    def state(self, model: Model):
        self.model = model
        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        self.addAsyncCleanup(client.aclose)
        return SimpleNamespace(
            db=self.engine, settings=Settings(api_key=SecretStr("fixture"), primary=Backend(
                url=AnyHttpUrl("http://model.test/v1"), model="fixture")), client=client,
            bridge=bridge.BridgeCache(), approvals=Approvals(b"\x00" * 32), secret_box=self.box,
            configured_tools=[], model_overrides=None, model_role_endpoints={},
            health_transport=httpx.MockTransport(self.fake.handler), health_bee=dict(BEE))

    async def revisions(self) -> list[tuple]:
        async with self.engine.connect() as connection:
            return [tuple(r) for r in await connection.execute(text(
                "SELECT rev, text, updated_by, reverted_from FROM health_about_revisions "
                "WHERE person_key = :p ORDER BY rev"), {"p": self.person})]

    @asynccontextmanager
    async def api(self):
        app = create_app()
        app.state.db, app.state.settings = self.engine, Settings(
            api_key="hg04", primary=Backend(url="http://model.test/v1", model="x"))
        app.state.secret_box = self.box
        app.state.health_transport = httpx.MockTransport(self.fake.handler)
        app.dependency_overrides[auth.session_user] = lambda: {"username": self.user, "role": "viewer"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://console.test") as client:
            yield client

    async def test_store_revisions_no_churn_revert_and_owner_only(self):
        e, p = self.engine, self.person
        await journal.set_about(e, p, journal.AboutUpdate(text="One.", updated_by="hale", expected_rev=0))
        await journal.set_about(e, p, journal.AboutUpdate(text="Two.", updated_by="user", reason="edit"))
        same = await journal.set_about(e, p, journal.AboutUpdate(text="Two.", updated_by="hale"))
        assert same.rev == 2 and len(await self.revisions()) == 2
        with self.assertRaises(store.VersionConflict):
            await journal.set_about(e, p, journal.AboutUpdate(text="Three.", expected_rev=1))
        restored = await journal.revert_about(e, p, 1)
        assert (restored.text, restored.rev, restored.updated_by) == ("One.", 3, "user")
        assert await self.revisions() == [(1, "One.", "hale", None), (2, "Two.", "user", None),
                                          (3, "One.", "user", 1)]
        rows = await journal.list_about_revisions(e, p)
        assert [r.rev for r in rows] == [3, 2, 1] and "+One." in rows[0].diff()
        assert rows[1].reason == "edit" and rows[0].reason == "Reverted to revision 1"
        with self.assertRaises(store.NotFound):
            await journal.revert_about(e, p, 99)
        await journal.set_about(e, p, journal.AboutUpdate(text="Four.", updated_by="hale"))
        with self.assertRaises(store.VersionConflict):  # listed at rev 3, Hale wrote rev 4
            await journal.revert_about(e, p, 2, expected_rev=3)
        assert (await journal.get_about(e, p)).text == "Four." and len(await self.revisions()) == 4
        admin = await journal.revert_about(e, p, 2, expected_rev=4, actor="admin-key")
        assert admin.rev == 5 and admin.updated_by == "user"
        assert (await journal.list_about_revisions(e, p))[0].reason == "Reverted to revision 2 by admin-key"
        self_revert = await journal.revert_about(e, p, 1, actor=p)
        assert (await journal.list_about_revisions(e, p))[0].reason == "Reverted to revision 1"
        assert self_revert.rev == 6
        for call in (lambda: journal.list_about_revisions(e, p, viewer_key=self.partner),
                     lambda: journal.revert_about(e, p, 1, viewer_key=self.partner)):
            with self.assertRaises(store.NotFound):
                await call()

    async def test_reflection_writes_revision_activity_diff_and_revert_restores(self):
        await journal.set_about(self.engine, self.person, journal.AboutUpdate(
            text="Who they are: Alice.\nTraining and recovery: rests a lot.", updated_by="user"))
        await journal.create_entry(self.engine, self.person, journal.JournalCreate(
            entry_on=date(2026, 11, 20), entry="Walked to work every day"))
        proposed = "Who they are: Alice.\nTraining and recovery: walks to work daily."
        state = self.state(Model([reflection(proposed)]))
        dry = await routines.run_now(self.person, "about_reflection", state=state, now=NOW, dry_run=True)
        assert dry["status"] == "ok" and "+Training and recovery: walks" in dry["message_md"]
        assert len(await self.revisions()) == 1
        request = self.model.requests[0]
        assert health_prompt.HEALTH_ROUTINE_ABOUT_REFLECTION in request["messages"][0]["content"]
        user = request["messages"][-1]["content"]
        assert "CURRENT ABOUT TEXT (rev 1, updated_by=user)" in user and "Walked to work" in user
        result = await routines.run_now(self.person, "about_reflection", {"slot": "2026-12-01"},
                                        state=self.state(Model([reflection(proposed)])), now=NOW)
        assert result["status"] == "ok", result
        assert [r[:3] for r in await self.revisions()] == [
            (1, "Who they are: Alice.\nTraining and recovery: rests a lot.", "user"), (2, proposed, "hale")]
        again = await routines.run_now(self.person, "about_reflection", {"slot": "2026-12-01@again"},
                                       state=self.state(Model([reflection(proposed)])), now=NOW)
        assert again["status"] == "skipped" and again["reason"] == routines.ABOUT_NO_CHANGE
        spaced = await routines.run_now(self.person, "about_reflection", {"slot": "2026-12-01@ws"},
                                        state=self.state(Model([reflection("  " + proposed + "\n\n")])), now=NOW)
        assert spaced["status"] == "skipped" and len(await self.revisions()) == 2
        unchanged = await routines.run_now(self.person, "about_reflection", {"slot": "2026-12-01@no"},
                                           state=self.state(Model([reflection("", update=False)])), now=NOW)
        assert unchanged["status"] == "skipped" and len(await self.revisions()) == 2
        leak = await routines.run_now(
            self.person, "about_reflection", {"slot": "2026-12-01@leak"}, now=NOW,
            state=self.state(Model([reflection(proposed + "\nBob weighs 95 kg.")])))
        assert leak["status"] == "failed" and leak["reason"] == routines.ABOUT_PRIVACY
        assert len(await self.revisions()) == 2
        async with self.api() as api:
            page = (await api.get("/admin/api/health/activity")).json()["entries"]
            about = [e for e in page if e["kind"] == "about_revision"]
            assert [e["rev"] for e in about] == [2, 1] and about[0]["updated_by"] == "hale"
            assert "-Training and recovery: rests a lot." in about[0]["diff"]
            assert "+Training and recovery: walks to work daily." in about[0]["diff"]
            assert about[0]["reason"] == "New walking habit"
            listed = (await api.get("/admin/api/health/about/revisions")).json()["revisions"]
            assert [r["rev"] for r in listed] == [2, 1] and "diff" in listed[0]
            stale = await api.post("/admin/api/health/about/revert", json={"rev": 1, "expected_rev": 1})
            assert stale.status_code == 409, stale.text
            reverted = await api.post("/admin/api/health/about/revert", json={"rev": 1, "expected_rev": 2})
            assert reverted.status_code == 200, reverted.text
            assert reverted.json()["rev"] == 3 and "rests a lot" in reverted.json()["text"]
            missing = await api.post("/admin/api/health/about/revert", json={"rev": 42})
            assert missing.status_code == 404
            other = await api.get("/admin/api/health/about/revisions", params={"person": self.partner})
            assert other.status_code == 403
        current = await journal.get_about(self.engine, self.person)
        assert current.text.endswith("rests a lot.") and current.rev == 3

    async def test_journal_and_about_routes_for_the_web_tab(self):
        """HG-05: journal CRUD with keyset paging, the partner's shared entries, about GET/PUT."""
        await store.ensure_profile(self.engine, self.partner)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE health_profiles SET partner_person_key = :a WHERE person_key = :b"),
                {"a": self.person, "b": self.partner})
        for visibility, words in (("partner", "Shared walk"), ("private", "Private note")):
            await journal.create_entry(self.engine, self.partner, journal.JournalCreate(
                entry_on=date(2026, 11, 2), entry=words, visibility=visibility))
        base = "/admin/api/health"
        async with self.api() as api:
            ids = []
            for day in (1, 2, 2, 3, 4):
                made = await api.post(f"{base}/journal", json={
                    "entry_on": f"2026-12-0{day}", "entry": f"Day {day}", "mood": 4, "positives": ["sun"]})
                assert made.status_code == 200, made.text
                ids.append(made.json()["id"])
            first = (await api.get(f"{base}/journal", params={"limit": 2})).json()
            assert [e["entry"] for e in first["entries"]] == ["Day 4", "Day 3"] and first["next_cursor"]
            assert [e["entry"] for e in first["partner_entries"]] == ["Shared walk"]
            second = (await api.get(f"{base}/journal", params={"limit": 2, "cursor": first["next_cursor"]})).json()
            assert [e["id"] for e in second["entries"]] == [ids[2], ids[1]] and second["partner_entries"] == []
            last = (await api.get(f"{base}/journal", params={"limit": 2, "cursor": second["next_cursor"]})).json()
            assert [e["entry"] for e in last["entries"]] == ["Day 1"] and last["next_cursor"] is None
            assert (await api.get(f"{base}/journal", params={"cursor": "nope"})).status_code == 400
            edited = await api.put(f"{base}/journal/{ids[0]}", json={"entry": "Day one", "visibility": "partner"})
            assert edited.status_code == 200 and edited.json()["entry"] == "Day one", edited.text
            assert (await api.put(f"{base}/journal/{ids[0]}", json={"entry": None})).status_code == 422
            secret = await api.post(f"{base}/journal", json={
                "entry_on": "2026-12-05", "entry": "token sk-abcdefghijklmnopqrstuvwxyz0123456789"})
            assert secret.status_code == 422, secret.text
            assert (await api.delete(f"{base}/journal/{ids[0]}")).json() == {"deleted": ids[0]}
            assert (await api.delete(f"{base}/journal/{ids[0]}")).status_code == 404
            shared = (await api.get(f"{base}/journal")).json()["partner_entries"]
            assert (await api.put(f"{base}/journal/{shared[0]['id']}", json={"entry": "x"})).status_code == 404
            assert (await api.get(f"{base}/journal", params={"person": self.partner})).status_code == 403
            empty = (await api.get(f"{base}/about")).json()
            assert (empty["text"], empty["rev"]) == ("", 0)
            saved = await api.put(f"{base}/about", json={"text": "Likes tea.", "expected_rev": 0})
            assert saved.status_code == 200 and saved.json()["rev"] == 1, saved.text
            stale = await api.put(f"{base}/about", json={"text": "Likes coffee.", "expected_rev": 0})
            assert stale.status_code == 409 and stale.json()["current"]["text"] == "Likes tea."
            listed = (await api.get(f"{base}/about/revisions")).json()["revisions"]
            assert listed[0]["updated_by"] == "user" and listed[0]["reason"] == "Edited on the Health page"
            assert (await api.get(f"{base}/about")).json()["rev"] == 1

    async def test_journal_summary_entry_dry_run_and_no_duplicate(self):
        empty = await routines.run_now(self.person, "journal_summary", {"slot": "2026-12-01@e"},
                                       state=self.state(Model(["{}"])), now=NOW)
        assert empty["status"] == "skipped" and self.model.requests == []
        await journal.create_entry(self.engine, self.person, journal.JournalCreate(
            entry_on=date(2026, 11, 28), entry="Slept badly, headache", symptoms=["headache"]))
        await journal.add_accomplishment(self.engine, self.person, journal.AccomplishmentCreate(
            text="Ran 5k", achieved_on=date(2026, 11, 29)))
        answer = json.dumps({"entry": "A tiring week with one strong run.", "positives": "Ran 5k",
                             "negatives": "none", "symptoms": "headache, fatigue"})
        dry = await routines.run_now(self.person, "journal_summary", state=self.state(Model([answer])),
                                     now=NOW, dry_run=True)
        assert dry["status"] == "ok" and "Positives: Ran 5k" in dry["message_md"]
        request = self.model.requests[0]
        assert health_prompt.HEALTH_ROUTINE_JOURNAL_SUMMARY in request["messages"][0]["content"]
        assert not request.get("tools")
        assert "Slept badly" in request["messages"][-1]["content"]
        assert len(await journal.list_entries(self.engine, self.person)) == 1
        for slot in ("2026-12-01", "2026-12-01@again"):
            result = await routines.run_now(self.person, "journal_summary", {"slot": slot},
                                            state=self.state(Model([answer])), now=NOW)
            assert result["status"] == "ok", result
        rows = await journal.list_entries(self.engine, self.person)
        assert len(rows) == 2 and rows[0].entry == "A tiring week with one strong run."
        assert (rows[0].positives, rows[0].negatives, rows[0].symptoms, rows[0].visibility) == (
            ["Ran 5k"], [], ["headache", "fatigue"], "private")

    async def test_lifehub_insight_put_and_dry_run(self):
        await store.set_connection(self.engine, self.person, healthhub_account_id=self.account,
                                   healthhub_subject="@hg4:test")
        text_value = "Line one\nLine two\nLine three\nLine four\nLine five\nLine six\nLine seven"
        dry = await routines.run_now(self.person, "lifehub_insights", state=self.state(Model([text_value])),
                                     now=NOW, dry_run=True)
        assert dry["status"] == "ok" and len(dry["message_md"].splitlines()) == 6
        assert not [c for c in self.fake.calls if c["method"] == "PUT"]
        assert health_prompt.HEALTH_ROUTINE_LIFEHUB_INSIGHTS in self.model.requests[0]["messages"][0]["content"]
        assert "LIFE HUB LAST 7 DAYS" in self.model.requests[0]["messages"][-1]["content"]
        # "The newest seven moods" may be months old: only this week's reach the model.
        rows = {"/lifehub/mood": {"mood": [{"date": "2026-11-30", "mood": "Recentmood"},
                                           {"date": "2026-04-22", "mood": "Oldmood"}]},
                "/lifehub/water": {"water": [{"date": "2026-04-15", "water_intake_ml": 3751}]},
                "/lifehub/symptoms": {"symptoms": [{"symptom": "oldache", "onset_at": "2026-04-02T08:00:00"}]}}
        real = self.fake.handler
        def with_rows(request):
            for path, answer in rows.items():
                if request.method == "GET" and request.url.path.endswith(path):
                    return httpx.Response(200, json=answer)
            return real(request)
        state = self.state(Model([text_value]))
        state.health_transport = httpx.MockTransport(with_rows)
        await routines.run_now(self.person, "lifehub_insights", state=state, now=NOW, dry_run=True)
        sent = self.model.requests[0]["messages"][-1]["content"]
        assert "Recentmood" in sent and not any(old in sent for old in ("Oldmood", "3751", "oldache"))
        result = await routines.run_now(self.person, "lifehub_insights", {"slot": "2026-12-01@07:00"},
                                        state=self.state(Model([text_value])), now=NOW)
        assert result["status"] == "ok", result
        puts = [c for c in self.fake.calls if c["method"] == "PUT" and c["path"] == "/lifehub/daily-insight"]
        assert len(puts) == 1 and puts[0]["body"]["recommendations"] == "See insight."


@requires_database
class AboutHistoryMigrationTests(unittest.TestCase):
    def test_upgrade_backfills_downgrade_drops_and_upgrade_again(self):
        person = f"hg4m-{uuid4().hex[:8]}"
        async def run(sql: str, **params):
            engine = create_async_engine(database_url())
            try:
                async with engine.begin() as connection:
                    result = await connection.execute(text(sql), params)
                    return result.fetchall() if result.returns_rows else []
            finally:
                await engine.dispose()
        import asyncio
        try:
            alembic_call("downgrade", "0077_background_failure")
            assert asyncio.run(run("SELECT to_regclass('health_about_revisions')")) == [(None,)]
            asyncio.run(run("INSERT INTO people (key, display_name, kind) VALUES (:k, 'M', 'adult')", k=person))
            asyncio.run(run("INSERT INTO health_about (person_key, text, rev, updated_by) "
                            "VALUES (:k, 'Old text', 4, 'user')", k=person))
            alembic_call("upgrade", "0078_health_about_history")
            alembic_call("upgrade", "0078_health_about_history")
            rows = asyncio.run(run("SELECT rev, text, updated_by FROM health_about_revisions "
                                   "WHERE person_key = :k", k=person))
            assert rows == [(4, "Old text", "user")]
        finally:
            alembic_call("upgrade", "head")
            asyncio.run(run("DELETE FROM people WHERE key = :k", k=person))


if __name__ == "__main__":
    unittest.main()
