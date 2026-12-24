"""The mail-triage Try-it routes (MT-21, 05 §5.1) against the disposable database.

Every check goes through the real FastAPI app with the console's ``session_user`` dependency
overridden, the way ``test_mailtriage_api_items.py`` signs a person in. The mailbox is
``test_mail``'s fake IMAP (:class:`FakeMailbox` through ``fake_imap``) and the model is an
``httpx.MockTransport`` on ``app.state.client``, so no test reaches a real mailbox, channel
or endpoint (06 §6.7).

MT-21's accept line is proved with those fakes: ``POST /profiles/{id}/test`` leaves the fake
mailbox without a single write verb, creates no ``mail_triage_items`` row (and no decision or
event row) and queues no job, while ``POST /profiles/{id}/test-alert`` adds exactly one
``mail_alert`` job per click and touches nothing else. The answer of ``/test`` is pinned to
the server's nested :class:`biflok.mailtriage.models.TestResult` — the shape the committed
web client's ``testResultView`` already normalises.

The checks that touch the database skip unless ``POSTGRES_DB=biflok_tool_test``.
"""

from __future__ import annotations

import asyncio
import json
import os
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_mail import collected_logs, fake_imap
from test_mailtriage_processor import DISMISSAL, IMPORTANT, Model, mailbox_of, writes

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
# ``mailbox_of`` holds one message, the processor fixture's lunch note, under this UID.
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
        # ``tokens_in``/``tokens_out`` are the usage counters of the server's TestResult
        # model (models.py), integer metering, not credentials; every other key may not
        # read like a secret.
        if key in ("tokens_in", "tokens_out"):
            continue
        assert not any(word in str(key).lower() for word in SECRET_WORDS), key


class TryIt:
    """The console over the disposable database, with two people, a profile and a mailbox each."""

    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="tryit-fixture-key", primary=Backend(url="http://model.test/v1", model="fixture"))
        self.app.state.secret_box = SecretBox(Fernet.generate_key().decode())
        self.app.state.model_overrides = None
        self.app.state.model_role_endpoints = None
        self.app.state.primary = None
        self.app.state.fallback = None
        self.app.state.http_client = None
        self.people = [f"mailtriage-tryit-{uuid4().hex[:8]}" for _ in range(2)]
        self.usernames = [f"mailtriage-tryit-user-{uuid4().hex[:8]}" for _ in range(3)]
        self.profiles: dict[str, int] = {}
        self.accounts: dict[str, int] = {}
        # One fake mailbox for the module's tests; the Try-it read must stay a PEEK.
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
                    "VALUES (:key, 'TryIt fixture', 'adult', 'Europe/Copenhagen')"), {"key": key})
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
        """Sweep this fixture's rows; jobs do not cascade from people, so they go first."""
        async with self.engine.begin() as connection:
            for statement in (
                "DELETE FROM jobs WHERE owner LIKE :prefix",
                "DELETE FROM mail_triage_profiles WHERE person_key LIKE :prefix",
                "DELETE FROM person_accounts WHERE person_key LIKE :prefix",
                "DELETE FROM people WHERE key LIKE :prefix",
            ):
                await connection.execute(text(statement), {"prefix": "mailtriage-tryit-%"})

    def model(self, answers) -> Model:
        """Wire the fake endpoint: what it answers, in order, on ``app.state.client``."""
        model = Model(list(answers))
        self.app.state.client = httpx.AsyncClient(
            transport=httpx.MockTransport(model.answer), trust_env=False)
        return model

    async def jobs(self, person: str | None = None) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT id, kind, message, status FROM jobs WHERE owner = :owner ORDER BY id
            """), {"owner": person or self.own})
            return [dict(row) for row in rows.mappings()]

    async def rows_created(self, profile_id: int) -> dict[str, int]:
        """The item, decision and event rows a Try-it call must never create."""
        async with self.engine.connect() as connection:
            items = await connection.scalar(text(
                "SELECT count(*) FROM mail_triage_items WHERE profile_id = :id"), {"id": profile_id})
            events = await connection.scalar(text(
                "SELECT count(*) FROM mail_triage_events WHERE profile_id = :id"), {"id": profile_id})
            decisions = await connection.scalar(text("""
                SELECT count(*) FROM mail_triage_decisions WHERE item_id IN (
                    SELECT id FROM mail_triage_items WHERE profile_id = :id)
            """), {"id": profile_id})
        return {"items": items, "decisions": decisions, "events": events}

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


# --- POST /profiles/{id}/test ---------------------------------------------------------------


@requires_database
def test_classify_by_uid_answers_the_nested_result_and_writes_nothing():
    async def exercise():
        async with TryIt() as console:
            console.model([IMPORTANT])
            console.mailbox.calls.clear()
            response = await _request(
                console, "post", f"/profiles/{console.profile}/test", json={"uid": UID})
            assert response.status_code == 200, response.text
            body = response.json()
            # The server's nested TestResult (models.py) is the canonical answer shape.
            assert set(body) == {"classification", "model_role", "model_name",
                                 "latency_ms", "tokens_in", "tokens_out"}
            classification = body["classification"]
            assert classification["important"] is True
            assert classification["category"] == "personal"
            assert classification["reason"] == IMPORTANT["reason"]
            assert body["model_role"] == "primary"
            assert body["model_name"] == "fixture"
            assert isinstance(body["latency_ms"], int) and body["latency_ms"] >= 0
            assert_no_secret(body)

            # The accept line: no item row, no decision or event row, no job, no STORE.
            assert await console.rows_created(console.profile) == {
                "items": 0, "decisions": 0, "events": 0}
            assert await console.jobs() == []
            assert writes(console.mailbox) == []
            assert console.mailbox.stores == []
            # The one read is a PEEK: the message is fetched without being marked seen.
            assert (UID, "(BODY.PEEK[])") in console.mailbox.fetched
            assert UID in console.mailbox.unseen
    asyncio.run(exercise())


@requires_database
def test_classify_by_raw_text_needs_no_mailbox_and_writes_nothing():
    async def exercise():
        async with TryIt() as console:
            model = console.model([DISMISSAL])
            console.mailbox.calls.clear()
            response = await _request(console, "post", f"/profiles/{console.profile}/test", json={
                "raw": {"from": "Shop <shop@example.dk>", "subject": "Offer today",
                        "body": "Today only"}})
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["classification"]["important"] is False
            assert body["classification"]["category"] == "marketing"
            assert model.calls == 1
            assert_no_secret(body)
            # Raw text never opens the mailbox at all, and nothing is stored or queued.
            assert console.mailbox.calls == []
            assert await console.rows_created(console.profile) == {
                "items": 0, "decisions": 0, "events": 0}
            assert await console.jobs() == []
    asyncio.run(exercise())


@requires_database
def test_classify_refusals_write_nothing_either():
    async def exercise():
        async with TryIt() as console:
            # A UID the mailbox does not hold is a 400, not a decision.
            console.model([IMPORTANT])
            console.mailbox.calls.clear()
            gone = await _request(
                console, "post", f"/profiles/{console.profile}/test", json={"uid": 999})
            assert gone.status_code == 400, gone.text
            assert "detail" in gone.json()
            assert writes(console.mailbox) == []

            # A model that cannot answer is a 400 and still writes nothing.
            console.model([500, 500])
            refused = await _request(console, "post", f"/profiles/{console.profile}/test", json={
                "raw": {"from": "a@b.dk", "subject": "Hi", "body": "Hello there"}})
            assert refused.status_code == 400, refused.text
            assert "detail" in refused.json()
            assert await console.rows_created(console.profile) == {
                "items": 0, "decisions": 0, "events": 0}
            assert await console.jobs() == []
            assert writes(console.mailbox) == []
    asyncio.run(exercise())


@requires_database
def test_the_test_request_body_is_validated():
    async def exercise():
        async with TryIt() as console:
            console.model([IMPORTANT])
            path = f"/profiles/{console.profile}/test"
            # Neither or both of uid/raw, an unknown field, an impossible UID.
            assert (await _request(console, "post", path, json={})).status_code == 422
            assert (await _request(console, "post", path, json={
                "uid": UID, "raw": {"from": "a@b.dk"}})).status_code == 422
            assert (await _request(console, "post", path, json={
                "uid": UID, "unexpected": True})).status_code == 422
            assert (await _request(console, "post", path, json={"uid": 0})).status_code == 422
            assert (await _request(console, "post", path, json={
                "raw": {"from": "a@b.dk", "unexpected": 1}})).status_code == 422
            # A raw message with no text at all names nothing to classify (the service's guard).
            empty = await _request(console, "post", path, json={
                "raw": {"from": "", "subject": "", "body": ""}})
            assert empty.status_code == 409, empty.text
            assert "detail" in empty.json()
            assert await console.rows_created(console.profile) == {
                "items": 0, "decisions": 0, "events": 0}
            assert await console.jobs() == []
            assert writes(console.mailbox) == []
    asyncio.run(exercise())


# --- POST /profiles/{id}/test-alert ----------------------------------------------------------


@requires_database
def test_test_alert_queues_exactly_one_mail_alert_job_per_click():
    async def exercise():
        async with TryIt() as console:
            console.mailbox.calls.clear()
            first = await _request(
                console, "post", f"/profiles/{console.profile}/test-alert", json={})
            assert first.status_code == 200, first.text
            assert set(first.json()) == {"job_id"}
            assert isinstance(first.json()["job_id"], int)
            assert_no_secret(first.json())

            jobs = await console.jobs()
            assert len(jobs) == 1
            assert jobs[0]["id"] == first.json()["job_id"]
            assert jobs[0]["kind"] == "mail_alert"
            assert jobs[0]["message"] == "Test alert from Postmaster"

            # Every press queues its own job: a second click is one more job, not a replay.
            second = await _request(
                console, "post", f"/profiles/{console.profile}/test-alert", json={})
            assert second.status_code == 200, second.text
            assert second.json()["job_id"] != first.json()["job_id"]
            jobs = await console.jobs()
            assert len(jobs) == 2
            assert [row["kind"] for row in jobs] == ["mail_alert", "mail_alert"]

            # Nothing else is written: no item row, no STORE, no mailbox contact at all.
            assert await console.rows_created(console.profile) == {
                "items": 0, "decisions": 0, "events": 0}
            assert console.mailbox.calls == []
            assert writes(console.mailbox) == []
    asyncio.run(exercise())


# --- Scope -----------------------------------------------------------------------------------


@requires_database
def test_a_non_admin_cannot_test_another_persons_profile():
    async def exercise():
        async with TryIt() as console:
            console.model([IMPORTANT])
            console.mailbox.calls.clear()
            # The other person, signed in as a viewer, gets a 404 — not a 403 — on both routes,
            # so a foreign profile id cannot be probed (05 §5.1).
            for path, body in (
                (f"/profiles/{console.profile}/test", {"uid": UID}),
                (f"/profiles/{console.profile}/test-alert", {}),
            ):
                response = await _request(
                    console, "post", path, username=console.usernames[1], json=body)
                assert response.status_code == 404, (path, response.text)
            # A profile id that does not exist is the same 404.
            assert (await _request(console, "post", "/profiles/999999999/test",
                                   json={"uid": UID})).status_code == 404
            assert (await _request(console, "post", "/profiles/999999999/test-alert",
                                   json={})).status_code == 404
            # Nothing was classified, queued or written by the refused calls.
            assert await console.jobs() == []
            assert await console.jobs(console.other) == []
            assert await console.rows_created(console.profile) == {
                "items": 0, "decisions": 0, "events": 0}
            assert console.mailbox.calls == []

            # The admin role opens nobody else's mail: the same 404, and no job.
            for path, body in (("test", {"uid": UID}), ("test-alert", {})):
                refused = await _request(
                    console, "post", f"/profiles/{console.foreign_profile}/{path}",
                    username=console.usernames[2], role="admin", json=body)
                assert refused.status_code == 404, (path, refused.text)
            assert await console.jobs(console.other) == []
            assert await console.jobs() == []
            assert await console.rows_created(console.foreign_profile) == {
                "items": 0, "decisions": 0, "events": 0}
            assert writes(console.mailbox) == []
    asyncio.run(exercise())


# --- Privacy ---------------------------------------------------------------------------------


@requires_database
def test_no_route_logs_mail_content_and_no_response_holds_a_secret():
    async def exercise():
        async with TryIt() as console:
            console.model([DISMISSAL])
            subject = "Confidential subject never in the logs"
            body_text = "secret-token-in-the-body-9f2c"
            with collected_logs() as records:
                classified = await _request(console, "post", f"/profiles/{console.profile}/test",
                                            json={"raw": {"from": "a@b.dk", "subject": subject,
                                                          "body": body_text}})
                queued = await _request(console, "post",
                                        f"/profiles/{console.profile}/test-alert", json={})
            assert classified.status_code == 200, classified.text
            assert queued.status_code == 200, queued.text
            for record in records:
                message = record.getMessage()
                assert subject not in message
                assert body_text not in message
                assert SECRET not in message
                if record.args:
                    args = json.dumps(record.args, default=str)
                    assert subject not in args
                    assert body_text not in args
                    assert SECRET not in args
            assert_no_secret(classified.json())
            assert_no_secret(queued.json())
    asyncio.run(exercise())
