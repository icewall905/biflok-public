"""S-05 phone feed: ``GET /admin/api/me/feed`` shape, sources, cursor, limit and scrubbing.

Every row is synthetic and written straight into a disposable database; no model, Home
Assistant, notification or network call is made.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
import test_hive_guardrails as guardrails
from sqlalchemy import text
from test_hive_guardrails import insert_automation_row, requires_database, run

from biflok import auth, phone_feed
from biflok.api import create_app
from biflok.config import Backend, Settings

pytestmark = requires_database
database = guardrails.database  # the disposable, migrated database fixture, used by name

T0 = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
LOCAL_TOKEN = "rtn_" + "A1b2C3d4E5f6G7h8I9j0"


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


async def make_person(engine, name: str) -> str:
    key = f"feed-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind) VALUES (:key, :name, 'adult')
        """), {"key": key, "name": name})
    return key


async def make_session(engine, person_key: str, role: str) -> dict:
    username = f"feed-{uuid4().hex[:8]}"
    token = secrets.token_urlsafe(32)
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO local_users (username, password_hash, role) VALUES (:username, 'x', :role)
        """), {"username": username, "role": role})
        await connection.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:person, 'console_user', :username, 'verified')
        """), {"person": person_key, "username": username})
        await connection.execute(text("""
            INSERT INTO admin_sessions (token_hash, username, expires_at)
            VALUES (:hash, :username, now() + interval '1 day')
        """), {"hash": auth.digest(token), "username": username})
    return {"cookie": f"biflok_session={token}"}


async def research(engine, person: str, status: str, finished: datetime | None, **values) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO research_reports (person_key, question, depth, status, summary, error, finished_at)
            VALUES (:person, :question, 'quick', :status, :summary, :error, :finished)
            RETURNING id
        """), {"person": person, "status": status, "finished": finished,
               "question": values.get("question", "Which heat pump?"),
               "summary": values.get("summary"), "error": values.get("error")}))


async def thread(engine, kind: str, ref: str, *, visibility: str = "household",
                 person_key: str | None = None) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO board_threads (topic, visibility, person_key, created_by_kind, created_by_ref)
            VALUES ('Garden plans', :visibility, :person, :kind, :ref) RETURNING id
        """), {"visibility": visibility, "person": person_key, "kind": kind, "ref": ref}))


async def post(engine, thread_id: int, kind: str, ref: str, body: str, created: datetime,
               hidden: bool = False) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO board_posts (thread_id, author_kind, author_ref, body, created_at, hidden_at)
            VALUES (:thread, :kind, :ref, :body, :created, CASE WHEN :hidden THEN now() END)
            RETURNING id
        """), {"thread": thread_id, "kind": kind, "ref": ref, "body": body, "created": created,
               "hidden": hidden}))


async def team_run(engine, person: str, status: str, finished: datetime | None, answer: str | None) -> int:
    async with engine.begin() as connection:
        team = f"feed-{uuid4().hex[:8]}"
        await connection.execute(text("""
            INSERT INTO teams (id, name, protocol, members) VALUES (:id, 'Advisors', 'debate', '[]'::jsonb)
        """), {"id": team})
        return int(await connection.scalar(text("""
            INSERT INTO team_runs (team_id, team_rev, person_key, question, status, answer, finished_at)
            VALUES (:team, 1, :person, 'Should we repaint?', :status, :answer, :finished) RETURNING id
        """), {"team": team, "person": person, "status": status, "answer": answer, "finished": finished}))


async def automation_run(engine, person: str, outcome: str, finished: datetime, error: str | None) -> int:
    automation = await insert_automation_row(
        engine, person_key=person, slug=f"feed-{uuid4().hex[:8]}", title="Car search",
    )
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automation_runs (automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                started_at, finished_at, outcome, error)
            VALUES (:automation, 1, 'scout', 1, 'manual', :finished, :finished, :outcome, :error)
            RETURNING id
        """), {"automation": automation, "finished": finished, "outcome": outcome, "error": error}))


async def reminder(engine, person: str, message: str, delivered: datetime | None) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at, status,
                delivered_at, person_key)
            VALUES (:person, :key, '\\x00', 'reminder', :message, :due, :status, :delivered, :person)
            RETURNING id
        """), {"person": person, "key": uuid4(), "message": message, "due": delivered or at(500),
               "status": "delivered" if delivered else "queued", "delivered": delivered}))


async def digest(engine, person: str, body: str, created: datetime) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO digest_items (person_key, text, created_at) VALUES (:person, :text, :created)
            RETURNING id
        """), {"person": person, "text": body, "created": created}))


def app_for(engine):
    app = create_app()
    app.state.db = engine
    app.state.configured_tools = []
    app.state.settings = Settings(
        api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        tools_enabled=True, tool_rounds=6,
    )
    return app


@pytest.fixture(scope="module")
def world(database):
    async def build():
        engine = database
        alice = await make_person(engine, "Alice")
        bob = await make_person(engine, "Bob")
        boss = await make_person(engine, "Boss")
        ids: dict = {"alice": alice, "bob": bob, "boss": boss}
        ids["research_done"] = await research(engine, alice, "done", at(1), summary="## Pick **model X**.")
        ids["research_failed"] = await research(engine, alice, "failed", at(2), error="Search was down")
        await research(engine, alice, "cancelled", at(3))
        await research(engine, alice, "writing", None)
        await research(engine, bob, "done", at(3), summary="Bob's report")

        started = await thread(engine, "person", alice)
        await post(engine, started, "person", alice, "Opening post", at(0))
        ids["board_bee"] = await post(engine, started, "bee", "scout", "Bee reply", at(4))
        await post(engine, started, "person", bob, "Hidden reply", at(4), hidden=True)
        joined = await thread(engine, "bee", "scout")
        await post(engine, joined, "person", bob, "Before Alice joined", at(1))
        await post(engine, joined, "person", alice, "Alice joins", at(2))
        ids["board_bob"] = await post(engine, joined, "person", bob, "Bob answers", at(5))
        ids["joined_thread"] = joined
        private = await thread(engine, "person", alice, visibility="person", person_key=bob)
        await post(engine, private, "person", bob, "Private to Bob", at(5))
        stranger = await thread(engine, "bee", "scout")
        await post(engine, stranger, "person", bob, "Not Alice's thread", at(5))

        ids["team_run"] = await team_run(engine, alice, "done", at(6), "Repaint in spring.")
        await team_run(engine, alice, "running", None, None)
        ids["auto_alice"] = await automation_run(engine, alice, "failed", at(7), "Site returned 500")
        ids["auto_bob"] = await automation_run(engine, bob, "budget_exceeded", at(8), None)
        await automation_run(engine, alice, "success", at(8), None)
        ids["reminder"] = await reminder(engine, alice, "Take the bins out", at(9))
        await reminder(engine, alice, "Not yet", None)
        ids["digest"] = await digest(engine, alice, "Two parcels arrived", at(10))
        ids["old_digest"] = await digest(engine, alice, "Old news", T0 - timedelta(days=8))
        ids["alice_cookie"] = await make_session(engine, alice, "viewer")
        ids["boss_cookie"] = await make_session(engine, boss, "admin")
        return ids

    return run(build())


def get(engine, cookie: dict | None, **params) -> httpx.Response:
    async def call():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_for(engine)), base_url="https://biflok.test",
        ) as client:
            return await client.get("/admin/api/me/feed", headers=cookie or {}, params=params)
    return run(call())


def test_feed_each_kind_shape_order_links_and_cursor(database, world):
    response = get(database, world["alice_cookie"], after=T0.isoformat())
    assert response.status_code == 200, response.text
    body = response.json()
    items = body["items"]
    assert [item["id"] for item in items] == [
        f"digest:{world['digest']}",
        f"reminder:{world['reminder']}",
        f"automation:{world['auto_alice']}",
        f"team_run:{world['team_run']}",
        f"board:{world['board_bob']}",
        f"board:{world['board_bee']}",
        f"research:{world['research_failed']}",
        f"research:{world['research_done']}",
    ]
    by_kind = {item["kind"]: item for item in items}
    assert set(by_kind) == {"digest", "reminder", "automation_failed", "team_run_done", "board_reply",
                            "research_failed", "research_done"}
    for item in items:
        assert set(item) == {"id", "kind", "title", "body", "at", "link"}
        assert len(item["body"]) <= phone_feed.MAX_BODY_CHARS
    assert by_kind["research_done"]["link"] == f"biflok://research/{world['research_done']}"
    assert by_kind["research_done"]["body"] == "Pick model X."
    assert by_kind["research_failed"]["body"] == "Search was down"
    assert by_kind["team_run_done"]["link"] == f"biflok://team-run/{world['team_run']}"
    assert by_kind["team_run_done"]["body"] == "Repaint in spring."
    assert by_kind["automation_failed"]["link"] == f"biflok://run/{world['auto_alice']}"
    assert by_kind["automation_failed"]["title"] == "Car search failed"
    assert by_kind["reminder"]["link"] == "biflok://reminders"
    assert by_kind["reminder"]["body"] == "Take the bins out"
    assert by_kind["digest"]["link"] == "biflok://today"
    assert items[4]["link"] == f"biflok://board/thread/{world['joined_thread']}"
    assert datetime.fromisoformat(items[0]["at"]) == at(10)
    assert datetime.fromisoformat(body["cursor"]) == at(10)


def test_feed_after_is_strictly_after_and_cursor_stays_when_empty(database, world):
    items = get(database, world["alice_cookie"], after=at(7).isoformat()).json()["items"]
    assert [item["kind"] for item in items] == ["digest", "reminder"]
    empty = get(database, world["alice_cookie"], after=at(10).isoformat()).json()
    assert empty["items"] == []
    assert datetime.fromisoformat(empty["cursor"]) == at(10)


def test_feed_default_window_is_seven_days(database, world):
    ids = [item["id"] for item in get(database, world["alice_cookie"]).json()["items"]]
    assert f"digest:{world['digest']}" in ids
    assert f"digest:{world['old_digest']}" not in ids


def test_feed_limit_bounds(database, world):
    items = get(database, world["alice_cookie"], after=T0.isoformat(), limit=2).json()["items"]
    assert [item["kind"] for item in items] == ["digest", "reminder"]
    for bad in (0, 201, "x"):
        assert get(database, world["alice_cookie"], limit=bad).status_code == 422


def test_feed_automation_failures_admin_sees_all_person_sees_own(database, world):
    alice = {item["id"] for item in get(database, world["alice_cookie"], after=T0.isoformat()).json()["items"]}
    assert f"automation:{world['auto_alice']}" in alice
    assert f"automation:{world['auto_bob']}" not in alice
    admin = get(database, world["boss_cookie"], after=T0.isoformat()).json()["items"]
    assert {item["id"] for item in admin} == {
        f"automation:{world['auto_alice']}", f"automation:{world['auto_bob']}",
    }
    bob_item = next(item for item in admin if item["id"] == f"automation:{world['auto_bob']}")
    assert bob_item["title"] == "Car search ran out of budget"


def test_feed_requires_a_session(database, world):
    assert get(database, None).status_code == 401


def test_feed_scrubs_secrets_and_caps_bodies(database, world):
    async def setup():
        person = await make_person(database, "Scrub")
        await digest(database, person, f"Your token is {LOCAL_TOKEN} keep it", at(20))
        await research(database, person, "done", at(21), question="api_key=hunter22 please",
                       summary="x " * 300 + "sk-" + "a" * 30)
        await reminder(database, person, "ghp_" + "b" * 30, at(22))
        return await make_session(database, person, "viewer")

    cookie = run(setup())
    items = get(database, cookie, after=at(19).isoformat()).json()["items"]
    dumped = json.dumps(items)
    assert LOCAL_TOKEN not in dumped and "rtn_A1b2" not in dumped
    assert "hunter22" not in dumped and "ghp_" not in dumped
    kinds = {item["kind"]: item for item in items}
    assert kinds["digest"]["body"] == "Your token is [redacted] keep it"
    assert kinds["reminder"]["body"] == "[redacted]"
    assert "[redacted]" in kinds["research_done"]["title"]
    assert len(kinds["research_done"]["body"]) == phone_feed.MAX_BODY_CHARS
    assert kinds["research_done"]["body"].endswith("…")


def test_scrub_unit():
    assert phone_feed.scrub(f"a\n\n  {LOCAL_TOKEN}\tb") == "a [redacted] b"
    assert phone_feed.scrub(None) == ""
    assert phone_feed.clip("abc", 2) == "a…"


async def conversation(engine, members: list[tuple[str, str, bool]], subject: str = "Groceries") -> int:
    async with engine.begin() as connection:
        conversation_id = int(await connection.scalar(text("""
            INSERT INTO board_conversations (subject, created_by_kind, created_by_ref)
            VALUES (:subject, :kind, :ref) RETURNING id
        """), {"subject": subject, "kind": members[0][0], "ref": members[0][1]}))
        for kind, ref, left in members:
            await connection.execute(text("""
                INSERT INTO board_conversation_members (conversation_id, member_kind, member_ref, left_at)
                VALUES (:id, :kind, :ref, CASE WHEN :left THEN now() END)
            """), {"id": conversation_id, "kind": kind, "ref": ref, "left": left})
    return conversation_id


async def message(engine, conversation_id: int, kind: str, ref: str, body: str, created: datetime) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO board_messages (conversation_id, author_kind, author_ref, body, created_at)
            VALUES (:id, :kind, :ref, :body, :created) RETURNING id
        """), {"id": conversation_id, "kind": kind, "ref": ref, "body": body, "created": created}))


async def triage_alert(
    engine, person: str, finished: datetime | None, *, from_name: str | None = "Bank",
    from_addr: str | None = "bank@example.test", subject: str | None = "Your statement",
    notification: str | None = "Postmaster: important mail from your bank.",
    important: bool = True, state: str = "done", action: str = "notified",
) -> int:
    async with engine.begin() as connection:
        profile = int(await connection.scalar(text("""
            INSERT INTO mail_triage_profiles (person_key, name)
            VALUES (:person, :name) RETURNING id
        """), {"person": person, "name": f"feed-{uuid4().hex[:8]}"}))
        return int(await connection.scalar(text("""
            INSERT INTO mail_triage_items (profile_id, uidvalidity, uid, from_name, from_addr,
                subject, notification, important, state, action, finished_at)
            VALUES (:profile, 7, :uid, :from_name, :from_addr, :subject, :notification,
                :important, :state, :action, :finished)
            RETURNING id
        """), {"profile": profile, "uid": int.from_bytes(uuid4().bytes[:4], "big"),
               "from_name": from_name, "from_addr": from_addr, "subject": subject,
               "notification": notification, "important": important, "state": state,
               "action": action, "finished": finished}))


def test_feed_mail_alerts_are_the_person_s_notified_important_items_only(database):
    async def scenario():
        engine = database
        erin = await make_person(engine, "Erin")
        frank = await make_person(engine, "Frank")
        delivered = await triage_alert(engine, erin, at(30), from_name="Doctor",
                                       notification=f"Important: call the clinic {LOCAL_TOKEN}")
        await triage_alert(engine, erin, at(31), important=False)  # not important
        await triage_alert(engine, erin, at(32), action="dry_run")  # never alerted
        await triage_alert(engine, erin, at(33), state="classified")  # not finished
        await triage_alert(engine, erin, at(28))  # before the cursor
        await triage_alert(engine, frank, at(35))  # another person's alert
        found = await phone_feed.feed(engine, erin, is_admin=False, after=at(29),
                                      limit=50, now=at(40))
        return delivered, [item for item in found["items"] if item["kind"] == "mail_alert"]

    delivered, items = run(scenario())
    assert [item["id"] for item in items] == [f"mail:{delivered}"]
    item = items[0]
    assert set(item) == {"id", "kind", "title", "body", "at", "link"}
    assert item["title"] == "Mail from Doctor"
    assert item["body"] == "Important: call the clinic [redacted]"
    assert item["link"] == f"biflok://mail-triage/items/{delivered}"
    assert datetime.fromisoformat(item["at"]) == at(30)
    assert LOCAL_TOKEN not in json.dumps(items)


def test_feed_brings_private_messages_from_others_in_conversations_the_person_is_in(database):
    async def scenario():
        engine = database
        carol = await make_person(engine, "Carol")
        dave = await make_person(engine, "Dave")
        mine = await conversation(engine, [("person", carol, False), ("person", dave, False),
                                           ("bee", "scout", False)])
        from_bee = await message(engine, mine, "bee", "scout", "Milk is low", at(3))
        await message(engine, mine, "person", carol, "My own message", at(4))
        from_dave = await message(engine, mine, "person", dave, "I'll buy some", at(5))
        left = await conversation(engine, [("person", dave, False), ("person", carol, True)])
        await message(engine, left, "person", dave, "After Carol left", at(6))
        others = await conversation(engine, [("person", dave, False), ("bee", "scout", False)])
        await message(engine, others, "bee", "scout", "Not for Carol", at(6))
        found = await phone_feed.feed(engine, carol, is_admin=True, after=T0)
        return mine, from_bee, from_dave, [item for item in found["items"] if item["kind"] == "board_message"]

    mine, from_bee, from_dave, items = run(scenario())
    assert [item["id"] for item in items] == [f"message:{from_dave}", f"message:{from_bee}"]
    assert items[0]["title"] == "Dave: Groceries"
    assert items[0]["body"] == "I'll buy some"
    assert {item["link"] for item in items} == {f"biflok://board/messages/{mine}"}
