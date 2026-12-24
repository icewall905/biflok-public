"""The mail-triage items routes (MT-19, 05 §5.1) against the disposable database.

Every check goes through the real FastAPI app with the console's ``session_user`` dependency
overridden, the way ``test_mailtriage_api_profiles.py`` signs a person in. Items are seeded with
:func:`biflok.mailtriage.store.insert_new` and then moved to their final state, so the rows the
routes answer are exactly what the store reads back. The mailbox is ``test_mail``'s fake IMAP
(:class:`FakeMailbox` through ``fake_imap``) and the model is an ``httpx.MockTransport`` on
``app.state.client``, so no test reaches a real mailbox, channel or endpoint (06 §6.7).

The checks that touch the database skip unless ``POSTGRES_DB=biflok_tool_test``.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_mail import collected_logs, fake_imap
from test_mailtriage_processor import (
    DISMISSAL,
    IMPORTANT,
    Model,
    mailbox_of,
    writes,
)

from biflok import auth, llm, usage
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.mailtriage import store
from biflok.mailtriage.models import ProfileCreate
from biflok.settings_store import SecretBox

BASE = "/admin/api/mail-triage"
SECRET = "app-password-should-never-leak"
SECRET_WORDS = ("secret", "password", "encrypted", "credential", "private_key", "token")
UIDVALIDITY = 700_400
UID = 5
requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)


@pytest.fixture(autouse=True)
def clean_llm():
    """A backend that refused in one test must not be passed over in the next."""
    llm.resting.clear()
    usage._calls.clear()
    usage._requests.clear()
    yield
    llm.resting.clear()
    usage._calls.clear()
    usage._requests.clear()


def keys_in(payload):
    """Every key in a JSON payload, however deeply it is nested."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            yield key
            yield from keys_in(value)
    elif isinstance(payload, list):
        for item in payload:
            yield from keys_in(item)


def assert_no_secret(payload):
    assert SECRET not in str(payload)
    for key in keys_in(payload):
        assert not any(word in str(key).lower() for word in SECRET_WORDS), key


class Items:
    """The console over the disposable database, with two people, a profile and a mailbox each."""

    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="items-fixture-key", primary=Backend(url="http://model.test/v1", model="fixture"))
        self.app.state.secret_box = SecretBox(Fernet.generate_key().decode())
        self.app.state.model_overrides = None
        self.app.state.model_role_endpoints = None
        self.app.state.primary = None
        self.app.state.fallback = None
        self.app.state.http_client = None
        self.people = [f"mailtriage-items-{uuid4().hex[:8]}" for _ in range(2)]
        self.usernames = [f"mailtriage-items-user-{uuid4().hex[:8]}" for _ in range(3)]
        self.profiles: dict[str, int] = {}
        self.accounts: dict[str, int] = {}
        self.uid = UID
        # One fake mailbox for the module's tests (``action="marked_read"`` items need it).
        self.mailbox = mailbox_of()
        self._fake_imap = fake_imap(self.mailbox)
        self._fake_imap.__enter__()

    @property
    def own(self):
        return self.people[0]

    @property
    def other(self):
        return self.people[1]

    @property
    def profile(self):
        return self.profiles[self.own]

    @property
    def foreign_profile(self):
        return self.profiles[self.other]

    async def __aenter__(self):
        await self._remove_leftovers()
        async with self.engine.begin() as connection:
            for key, username in zip(self.people, self.usernames[:2]):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:key, 'Items fixture', 'adult', 'Europe/Copenhagen')"), {"key": key})
                await connection.execute(text(
                    "INSERT INTO person_identities (person_key, kind, value, trust) "
                    "VALUES (:key, 'console_user', :username, 'verified')"),
                    {"key": key, "username": username})
                # A profile needs the person's own IMAP account (02 §2.1).
                self.accounts[key] = await connection.scalar(text("""
                    INSERT INTO person_accounts (person_key, kind, label, enabled, config, secret)
                    VALUES (:person, 'imap', 'Fixture mail', true, CAST(:config AS jsonb), :secret)
                    RETURNING id
                """), {"person": key, "secret": self.app.state.secret_box.encrypt(SECRET),
                       "config": '{"host": "imap.example", "username": "me@example"}'})
            # The admin is linked too: person_for asks for a person when none is named.
            await connection.execute(text(
                "INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:key, 'console_user', :username, 'verified')"),
                {"key": self.own, "username": self.usernames[2]})
        for person, name in zip(self.people, ("Personal mail", "Theirs")):
            profile = await store.create_profile(
                self.engine, person, ProfileCreate(account_id=self.accounts[person], name=name),
                created_by="tester")
            self.profiles[person] = profile.id
        return self

    async def __aexit__(self, *_):
        self._fake_imap.__exit__(None, None, None)
        await self._remove_leftovers()
        await self.engine.dispose()

    async def _remove_leftovers(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE :prefix"), {"prefix": "mailtriage-items-%"})

    async def item(self, profile_id: int, *, at: datetime | None = None, uid: int | None = None,
                   uidvalidity: int = UIDVALIDITY, **values) -> int:
        """One seeded item, moved to its final columns; ``at`` sets ``created_at``."""
        if uid is None:
            self.uid += 1
            uid = self.uid
        item_id = await store.insert_new(self.engine, profile_id, uidvalidity, uid, {
            "subject": f"Seeded subject {uid}",
            "from_addr": values.pop("from_addr", f"sender{uid}@example.com"),
            "from_name": values.pop("from_name", "Sender Person"),
        })
        assert item_id is not None
        if at is not None:
            values["created_at"] = at
        if values:
            await self.set(item_id, **values)
        return item_id

    async def set(self, item_id: int, **values) -> None:
        assignments = ", ".join(f"{key} = :{key}" for key in values)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                f"UPDATE mail_triage_items SET {assignments} WHERE id = :id"),
                {"id": item_id, **values})

    async def set_profile(self, profile_id: int, **values) -> None:
        """Move one profile s settings (``dry_run`` and the like) to what a test needs."""
        assignments = ", ".join(f"{key} = :{key}" for key in values)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                f"UPDATE mail_triage_profiles SET {assignments} WHERE id = :id"),
                {"id": profile_id, **values})

    def uidvalidity(self, uid: int = UID) -> int:
        """The fake mailbox's UIDVALIDITY, so a ``STORE`` passes its own folder check."""
        return int(self.mailbox.uidvalidity)

    async def row(self, item_id: int) -> dict:
        async with self.engine.connect() as connection:
            return dict((await connection.execute(
                text("SELECT * FROM mail_triage_items WHERE id = :id"), {"id": item_id})
            ).mappings().one())

    async def jobs(self, person: str | None = None) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT id, kind, message, status FROM jobs WHERE owner = :owner ORDER BY id
            """), {"owner": person or self.own})
            return [dict(row) for row in rows.mappings()]

    def model(self, answers) -> Model:
        """Wire the fake endpoint: what it answers, in order, on ``app.state.client``."""
        model = Model(list(answers))
        self.app.state.client = httpx.AsyncClient(
            transport=httpx.MockTransport(model.answer), trust_env=False)
        return model

    def signed_in(self, username=None, role="viewer"):
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": self.usernames[0] if username is None else username, "role": role,
        }
        return self

    def create(self, username, role="viewer"):
        return self.signed_in(username, role)

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                 base_url="http://console.test")


async def _request(console, method: str, path: str, *, username=None, role="viewer", **kwargs):
    console.signed_in(username, role)
    try:
        async with console.client() as api:
            return await getattr(api, method)(f"{BASE}{path}", **kwargs)
    finally:
        console.app.dependency_overrides.clear()


async def _add_decision(console, item_id: int, answer: dict, *, kind="rerun", applied=False) -> int:
    return await store.add_decision(console.engine, item_id, answer, kind=kind, applied=applied)


# --- GET /items: filters, cursor, scope -----------------------------------------------------


@requires_database
def test_items_list_shape_filters_and_decision():
    async def exercise():
        async with Items() as console:
            # A date range bounded by the rows: every other row is "now", so only the three
            # dated rows can answer a window that ends before the others were created.
            done_late = await console.item(
                console.profile, at=datetime(2001, 1, 3, 12, tzinfo=UTC), state="done",
                important=True, upgraded=False, confidence=0.9, category="personal",
                action="notified", decided_by="model", model_name="fixture")
            upgraded = await console.item(
                console.profile, at=datetime(2001, 1, 3, 11, tzinfo=UTC), state="done",
                important=True, upgraded=True, category="work", action="notified")
            dismissed = await console.item(
                console.profile, at=datetime(2001, 1, 3, 10, tzinfo=UTC), state="done",
                important=False, upgraded=False, category="marketing", action="marked_read",
                subject="Newsletter from the shop", from_addr="news@shop.example")
            deferred = await console.item(console.profile, state="deferred", attempts=3)
            skipped = await console.item(console.profile, state="skipped", skip_reason="already_read")
            pending = await console.item(console.profile, state="retry_wait", attempts=1)

            listed = await _request(console, "get", "/items")
            assert listed.status_code == 200, listed.text
            body = listed.json()
            assert set(body) == {"items", "next_cursor"}
            ids = [row["id"] for row in body["items"]]
            assert ids[0] == pending and set(ids) == {
                done_late, upgraded, dismissed, deferred, skipped, pending}
            first = next(row for row in body["items"] if row["id"] == done_late)
            assert first["received_at"] is not None and first["decision"] == "important"
            assert first["profile_id"] == console.profile
            assert first["action"] == "notified"
            assert first["corrected"] is False and first["user_verdict"] is None
            decisions = {row["id"]: row["decision"] for row in body["items"]}
            assert decisions[upgraded] == "upgraded"
            assert decisions[dismissed] == "not_important"
            assert decisions[deferred] == "deferred"
            assert decisions[skipped] == "skipped"
            assert decisions[pending] == "pending"

            def ids_of(response):
                assert response.status_code == 200, response.text
                return {row["id"] for row in response.json()["items"]}

            for params, expected in [
                ({"decision": "important"}, {done_late}),
                ({"decision": "upgraded"}, {upgraded}),
                ({"decision": "not_important"}, {dismissed}),
                ({"decision": "deferred"}, {deferred}),
                ({"decision": "skipped"}, {skipped}),
                ({"decision": "pending"}, {pending}),
                ({"category": "marketing"}, {dismissed}),
                ({"action": "marked_read"}, {dismissed}),
                ({"state": "done"}, {done_late, upgraded, dismissed}),
                ({"q": "newsletter"}, {dismissed}),
                ({"q": "SHOP.EXAMPLE"}, {dismissed}),
                ({"profile": console.profile}, {done_late, upgraded, dismissed, deferred, skipped, pending}),
                # ``since``/``until`` bound ``created_at`` (the row's ``received_at``), the same
                # contract the store tests pin and the Activity page's live poll relies on:
                # ``since`` is inclusive and one-sided, so the rows created "now" answer a
                # ``since`` in 2001 too; only ``until`` excludes them.
                ({"since": "2001-01-03T10:30:00Z"},
                 {done_late, upgraded, deferred, skipped, pending}),
                ({"until": "2001-01-03T10:30:00Z"}, {dismissed}),
                # A value without a zone is read as UTC, not the session's zone: the naive
                # cases must answer exactly what the same instant with a zone answers.
                ({"since": "2001-01-03T10:00:00"},
                 {done_late, upgraded, dismissed, deferred, skipped, pending}),
                ({"until": "2001-01-03T10:00:00"}, {dismissed}),
            ]:
                assert ids_of(await _request(console, "get", "/items", params=params)) == expected, params

            # The naive reading is pinned to UTC: same instant, same rows, zone or no zone.
            for naive, zoned in [("2001-01-03T10:00:00", "2001-01-03T10:00:00Z"),
                                 ("2001-01-03T10:30:00", "2001-01-03T10:30:00Z")]:
                for key in ("since", "until"):
                    without_zone = await _request(console, "get", "/items", params={key: naive})
                    with_zone = await _request(console, "get", "/items", params={key: zoned})
                    assert ids_of(without_zone) == ids_of(with_zone), (key, naive)

            # A decision the caller cannot spell, or an impossible limit, is refused.
            assert (await _request(console, "get", "/items",
                                   params={"decision": "maybe"})).status_code == 422
            assert (await _request(console, "get", "/items", params={"limit": 0})).status_code == 422
            assert (await _request(console, "get", "/items", params={"limit": 101})).status_code == 422
    asyncio.run(exercise())


@requires_database
def test_items_cursor_pages_without_duplicates_and_limits():
    async def exercise():
        async with Items() as console:
            seeded = [
                await console.item(console.profile, at=datetime(2026, 12, 17, 9, minute, tzinfo=UTC))
                for minute in range(5)
            ]
            seen: list[int] = []
            cursor = None
            pages = 0
            while True:
                params = {"limit": 2}
                if cursor is not None:
                    params["cursor"] = cursor
                page = await _request(console, "get", "/items", params=params)
                assert page.status_code == 200, page.text
                payload = page.json()
                seen.extend(row["id"] for row in payload["items"])
                pages += 1
                cursor = payload["next_cursor"]
                if cursor is None:
                    break
            assert pages == 3
            assert len(seen) == len(set(seen)) == 5
            assert set(seen) == set(seeded)
            # Newest first: created_at desc, id desc.
            assert seen == list(reversed(seeded))

            # The last full page still names a cursor; the page after it is empty.
            first = (await _request(console, "get", "/items", params={"limit": 5})).json()
            assert len(first["items"]) == 5 and first["next_cursor"] is not None
            after = (await _request(console, "get", "/items",
                                    params={"limit": 5, "cursor": first["next_cursor"]})).json()
            assert after == {"items": [], "next_cursor": None}

            invalid = await _request(console, "get", "/items", params={"cursor": "not-a-cursor"})
            assert invalid.status_code == 400, invalid.text
            assert "detail" in invalid.json()

            # No limit means 50: seed 51 rows and confirm the default page holds 50.
            for index in range(46):
                await console.item(console.profile, uid=10_000 + index)
            default = (await _request(console, "get", "/items")).json()
            assert len(default["items"]) == 50
            capped = (await _request(console, "get", "/items", params={"limit": 100})).json()
            assert len(capped["items"]) == 51
    asyncio.run(exercise())


@requires_database
def test_items_scope_pins_every_caller_to_their_own_mail():
    async def exercise():
        async with Items() as console:
            mine = await console.item(console.profile)
            theirs = await console.item(console.foreign_profile)

            async def viewer_scope():
                listed = await _request(console, "get", "/items")
                assert listed.status_code == 200, listed.text
                assert [row["id"] for row in listed.json()["items"]] == [mine]
                # The other person's profile is invisible: a 404, not an empty list or a 403.
                foreign = await _request(console, "get", "/items",
                                         params={"profile": console.foreign_profile})
                assert foreign.status_code == 404, foreign.text
                # Asking for another person by name is refused, as person_for says.
                asked = await _request(console, "get", "/items", params={"person": console.other})
                assert asked.status_code == 403, asked.text
                # A foreign item is a 404, not a 403 (ids cannot be probed).
                assert (await _request(console, "get", f"/items/{theirs}")).status_code == 404

            async def admin_scope():
                everything = await _request(
                    console, "get", "/items", username=console.usernames[2], role="admin")
                assert everything.status_code == 200, everything.text
                assert [row["id"] for row in everything.json()["items"]] == [mine]
                narrowed = await _request(
                    console, "get", "/items", username=console.usernames[2], role="admin",
                    params={"person": console.own})
                assert [row["id"] for row in narrowed.json()["items"]] == [mine]
                assert (await _request(
                    console, "get", f"/items/{theirs}", username=console.usernames[2],
                    role="admin")).status_code == 404
                for person in (console.other, "nobody"):
                    assert (await _request(
                        console, "get", "/items", username=console.usernames[2], role="admin",
                        params={"person": person})).status_code == 403

            await viewer_scope()
            their_list = await _request(console, "get", "/items",
                                        username=console.usernames[1])
            assert their_list.status_code == 200, their_list.text
            assert [row["id"] for row in their_list.json()["items"]] == [theirs]
            await admin_scope()
    asyncio.run(exercise())


# --- GET /items/{id}: the detail shape ------------------------------------------------------


@requires_database
def test_item_detail_holds_the_full_shape_no_secret_and_no_body_in_the_list():
    async def exercise():
        async with Items() as console:
            item_id = await console.item(
                console.profile, state="done", important=False, confidence=0.8,
                category="marketing", action="marked_read", decided_by="model",
                reason="A routine newsletter.", body_excerpt="Only in the detail.",
                link_hosts=["shop.example"], to_addr="me@example.dk")
            decision_id = await _add_decision(
                console, item_id, DISMISSAL, kind="initial", applied=True)
            async with console.engine.begin() as connection:
                await connection.execute(text(
                    "INSERT INTO mail_triage_events (profile_id, item_id, kind, detail) "
                    "VALUES (:profile, :item, 'marked_read', CAST(:detail AS jsonb))"),
                    {"profile": console.profile, "item": item_id, "detail": '{"uid": 5}'})

            listed = (await _request(console, "get", "/items")).json()["items"][0]
            assert "body_excerpt" not in listed

            detail = await _request(console, "get", f"/items/{item_id}")
            assert detail.status_code == 200, detail.text
            body = detail.json()
            for key in ("received_at", "sent_at", "from_name", "from_addr", "subject", "state",
                        "decision", "important", "upgraded", "confidence", "category", "action",
                        "decided_by", "model_name", "corrected", "user_verdict",
                        "body_excerpt", "link_hosts", "images", "notification", "notify_detail",
                        "decisions", "events", "message_id", "to_addr", "has_attachments",
                        "body_source", "reason", "attempts"):
                assert key in body, key
            assert body["decision"] == "not_important"
            assert body["body_excerpt"] == "Only in the detail."
            assert body["link_hosts"] == ["shop.example"]
            assert body["images"] == {} and body["notify_detail"] == {}
            assert body["to_addr"] == "me@example.dk"
            assert [row["id"] for row in body["decisions"]] == [decision_id]
            assert body["decisions"][0]["applied"] is True
            assert [row["kind"] for row in body["events"]] == ["marked_read"]
            assert body["events"][0]["detail"] == {"uid": 5}
            assert_no_secret(body)
            assert_no_secret(listed)

            missing = await _request(console, "get", "/items/999999999")
            assert missing.status_code == 404, missing.text
    asyncio.run(exercise())


# --- POST /items/{id}/correct ---------------------------------------------------------------


@requires_database
def test_correct_records_the_verdict_and_event_and_marks_unread():
    async def exercise():
        async with Items() as console:
            item_id = await console.item(
                console.profile, state="done", important=False, action="marked_read", uid=UID, uidvalidity=console.uidvalidity(UID))
            mailbox = console.mailbox
            mailbox.unseen = set()
            mailbox.calls.clear()

            corrected = await _request(
                console, "post", f"/items/{item_id}/correct",
                json={"verdict": "important", "note": "This mattered.", "mark_unread": True})
            assert corrected.status_code == 200, corrected.text
            body = corrected.json()
            assert body["user_verdict"] == "important"
            assert body["corrected"] is True
            assert body["user_note"] == "This mattered."
            assert body["corrected_at"] is not None
            kinds = [row["kind"] for row in body["events"]]
            assert "corrected" in kinds and kinds[-1] == "marked_unread"
            assert next(row["detail"] for row in body["events"]
                        if row["kind"] == "corrected") == {"verdict": "important"}
            # The one allowed write: -FLAGS \Seen on the one message.
            assert writes(mailbox) == [("uid", "STORE", str(UID), "-FLAGS.SILENT (\\Seen)")]
            assert UID in mailbox.unseen

            # Unknown fields are refused, and so is a verdict outside the two allowed ones.
            assert (await _request(console, "post", f"/items/{item_id}/correct",
                                   json={"verdict": "important", "extra": 1})).status_code == 422
            assert (await _request(console, "post", f"/items/{item_id}/correct",
                                   json={"verdict": "maybe"})).status_code == 422
    asyncio.run(exercise())


@requires_database
def test_correct_mark_unread_is_refused_on_an_important_item():
    async def exercise():
        async with Items() as console:
            item_id = await console.item(
                console.profile, state="done", important=True, action="marked_read", uid=UID, uidvalidity=console.uidvalidity(UID))
            mailbox = console.mailbox
            mailbox.unseen = set()
            mailbox.calls.clear()
            refused = await _request(
                console, "post", f"/items/{item_id}/correct",
                json={"verdict": "not_important", "mark_unread": True})
            assert refused.status_code == 409, refused.text
            assert "detail" in refused.json()
            assert writes(mailbox) == []
            assert (await console.row(item_id))["user_verdict"] is None
    asyncio.run(exercise())


# --- POST /items/{id}/rerun -----------------------------------------------------------------


@requires_database
def test_rerun_stores_an_unapplied_decision_and_does_not_act():
    async def exercise():
        async with Items() as console:
            await console.set_profile(console.profile, dry_run=False)
            item_id = await console.item(
                console.profile, state="done", important=False, action="marked_read", uid=UID, uidvalidity=console.uidvalidity(UID))
            mailbox = console.mailbox
            mailbox.calls.clear()
            console.model([IMPORTANT])
            rerun = await _request(console, "post", f"/items/{item_id}/rerun")
            assert rerun.status_code == 200, rerun.text
            decision = rerun.json()
            assert decision["kind"] == "rerun"
            assert decision["applied"] is False
            assert decision["important"] is True
            assert decision["item_id"] == item_id
            row = await console.row(item_id)
            assert row["important"] is False  # the item itself is untouched
            assert row["action"] == "marked_read"
            assert writes(mailbox) == []
            assert await console.jobs() == []
    asyncio.run(exercise())


# --- POST /items/{id}/decisions/{decision_id}/apply -----------------------------------------


@requires_database
def test_apply_in_a_dry_run_copies_the_decision_and_writes_nothing():
    async def exercise():
        async with Items() as console:
            item_id = await console.item(console.profile, state="done", important=True, uid=UID, uidvalidity=console.uidvalidity(UID))
            decision_id = await _add_decision(
                console, item_id, DISMISSAL, kind="rerun", applied=False)
            mailbox = console.mailbox
            mailbox.calls.clear()
            applied = await _request(
                console, "post", f"/items/{item_id}/decisions/{decision_id}/apply")
            assert applied.status_code == 200, applied.text
            body = applied.json()
            assert body["important"] is False
            assert body["action"] == "dry_run"
            assert [row["id"] for row in body["decisions"] if row["applied"]] == [decision_id]
            assert writes(mailbox) == []
            assert await console.jobs() == []

            # A decision that is not this item's is a 404.
            other = await console.item(console.profile)
            foreign_decision = await _add_decision(console, other, IMPORTANT)
            assert (await _request(
                console, "post", f"/items/{item_id}/decisions/{foreign_decision}/apply")
            ).status_code == 404
    asyncio.run(exercise())


@requires_database
def test_apply_outside_a_dry_run_marks_a_dismissal_read():
    async def exercise():
        async with Items() as console:
            await console.set_profile(console.profile, dry_run=False)
            item_id = await console.item(console.profile, state="done", important=True, uid=UID, uidvalidity=console.uidvalidity(UID))
            decision_id = await _add_decision(
                console, item_id, DISMISSAL, kind="rerun", applied=False)
            mailbox = console.mailbox
            mailbox.calls.clear()
            applied = await _request(
                console, "post", f"/items/{item_id}/decisions/{decision_id}/apply")
            assert applied.status_code == 200, applied.text
            body = applied.json()
            assert body["important"] is False and body["action"] == "marked_read"
            assert writes(mailbox) == [("uid", "STORE", str(UID), "+FLAGS.SILENT (\\Seen)")]
    asyncio.run(exercise())


# --- POST /items/{id}/retry -----------------------------------------------------------------


@requires_database
def test_retry_resets_a_deferred_item_and_refuses_a_done_one():
    async def exercise():
        async with Items() as console:
            item_id = await console.item(
                console.profile, state="deferred", attempts=12, last_error="It kept failing.")
            retried = await _request(console, "post", f"/items/{item_id}/retry")
            assert retried.status_code == 200, retried.text
            body = retried.json()
            assert body["state"] == "new"
            assert body["attempts"] == 0
            assert body["decision"] == "pending"
            assert body["last_error"] is None

            waiting = await console.item(console.profile, state="retry_wait", attempts=4)
            assert (await _request(console, "post", f"/items/{waiting}/retry")).status_code == 200

            done = await console.item(console.profile, state="done", important=False)
            refused = await _request(console, "post", f"/items/{done}/retry")
            assert refused.status_code == 409, refused.text
            assert "detail" in refused.json()
            assert (await console.row(done))["state"] == "done"
    asyncio.run(exercise())


# --- POST /items/{id}/mark-unread -----------------------------------------------------------


@requires_database
def test_mark_unread_sends_one_minus_seen_and_guards_important_and_wrong_action():
    async def exercise():
        async with Items() as console:
            item_id = await console.item(
                console.profile, state="done", important=False, action="marked_read", uid=UID, uidvalidity=console.uidvalidity(UID))
            mailbox = console.mailbox
            mailbox.unseen = set()
            mailbox.calls.clear()
            marked = await _request(console, "post", f"/items/{item_id}/mark-unread")
            assert marked.status_code == 200, marked.text
            assert [row["kind"] for row in marked.json()["events"]][-1] == "marked_unread"
            assert writes(mailbox) == [("uid", "STORE", str(UID), "-FLAGS.SILENT (\\Seen)")]
            assert UID in mailbox.unseen

            # An important item that was marked read is still refused, with no STORE.
            important = await console.item(
                console.profile, state="done", important=True, action="marked_read", uid=7)
            refused = await _request(console, "post", f"/items/{important}/mark-unread")
            assert refused.status_code == 409, refused.text
            assert "detail" in refused.json()

            # An item Postmaster did not mark read is refused too (nothing was ever seen).
            notified = await console.item(console.profile, state="done", important=True,
                                          action="notified", uid=8)
            assert (await _request(console, "post", f"/items/{notified}/mark-unread")
                    ).status_code == 409
            assert writes(mailbox) == [("uid", "STORE", str(UID), "-FLAGS.SILENT (\\Seen)")]
    asyncio.run(exercise())


@requires_database
def test_actions_on_a_foreign_item_are_404():
    async def exercise():
        async with Items() as console:
            theirs = await console.item(
                console.foreign_profile, state="done", important=False, action="marked_read")
            mailbox = console.mailbox
            mailbox.calls.clear()
            for path, body in (
                ("correct", {"verdict": "important"}),
                ("rerun", None),
                ("retry", None),
                ("mark-unread", None),
            ):
                kwargs = {"json": body} if body is not None else {}
                response = await _request(console, "post", f"/items/{theirs}/{path}", **kwargs)
                assert response.status_code == 404, (path, response.text)
            assert writes(mailbox) == []
    asyncio.run(exercise())


@requires_database
def test_no_route_logs_a_subject_or_a_body_and_no_response_holds_a_secret():
    async def exercise():
        async with Items() as console:
            subject = "Confidential subject never in the logs"
            item_id = await console.item(
                console.profile, state="done", important=False, action="marked_read",
                uid=UID, uidvalidity=console.uidvalidity(UID), body_excerpt="The body words.")
            await console.set(item_id, subject=subject)
            with collected_logs() as records:
                listed = await _request(console, "get", "/items")
                detail = await _request(console, "get", f"/items/{item_id}")
            for record in records:
                assert subject not in record.getMessage()
                assert "The body words." not in record.getMessage()
            for response in (listed, detail):
                assert response.status_code == 200, response.text
                assert_no_secret(response.json())
    asyncio.run(exercise())
