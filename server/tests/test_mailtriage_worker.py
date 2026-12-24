"""MT-16: the worker loop — one tick, its failures, its switches and its housekeeping.

Every mailbox is ``test_mail.py``'s :class:`FakeMailbox` behind a fake IMAP server routed to
the saved account's port, opened through the same ``SecretBox`` and ``mail.account_by_id`` path
as production, and every model call is an ``httpx.MockTransport``, so no test opens a real
connection, reads a real mailbox or reaches a real endpoint. Profiles, accounts and items are
real rows in the disposable database; the pure helpers (kill switch, eligibility, lock keys,
purge schedule) also run without it.
"""

from __future__ import annotations

import asyncio
import imaplib
import json
import logging
import os
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_mail import FakeMailbox

from biflok import jobs, llm, usage
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.mailtriage import store, worker
from biflok.mailtriage.models import MAX_PER_TICK, ProfileCreate
from biflok.settings_store import SecretBox

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
UIDVALIDITY = 900_100
HOST = "imap.example"
USER = "me@example.dk"
PRIMARY_URL = "http://primary.test/v1"
PASSWORD = "fixture-mail-app-password"

DISMISSAL = {
    "important": False,
    "confidence": 0.92,
    "category": "marketing",
    "reason": "A routine newsletter.",
    "notification": "",
}


def message(uid: int) -> str:
    return (
        f"Date: Mon, 15 Dec 2026 09:0{uid % 10}:00 +0100\r\n"
        f"From: Sender {uid} <sender{uid}@example.dk>\r\n"
        "To: me@example.dk\r\n"
        f"Subject: Worker message {uid}\r\n"
        f"Message-ID: <worker-{uid}@example.dk>\r\n"
        "\r\nShall we meet at 15:00?\r\n"
    )


class Model:
    """A fake endpoint: answers with the queued verdicts and counts its requests."""

    def __init__(self, answers: list) -> None:
        self.answers = list(answers)
        self.calls = 0

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        value = self.answers.pop(0) if self.answers else dict(DISMISSAL)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": json.dumps(value)},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 15},
        })


def state_of(engine, box: SecretBox, model: Model | None = None) -> SimpleNamespace:
    """The worker's state: the DB, the SecretBox for the saved mailbox and a fake model client."""

    return SimpleNamespace(
        db=engine,
        secret_box=box,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport((model or Model([])).answer), trust_env=False),
        settings=Settings(api_key="fixture", primary=Backend(url=PRIMARY_URL, model="primary-model")),
        model_overrides=None,
        model_role_endpoints=None,
        primary=model,
        fallback=None,
        http_client=None,
    )


class PureTests(unittest.TestCase):
    """What does not need a database."""

    def test_the_kill_switch_is_exactly_true(self):
        self.assertTrue(worker.disabled({"BIFLOK_MAILTRIAGE_DISABLED": "true"}))
        self.assertTrue(worker.disabled({"BIFLOK_MAILTRIAGE_DISABLED": " TRUE "}))
        for value in ("1", "yes", "false", ""):
            self.assertFalse(worker.disabled({"BIFLOK_MAILTRIAGE_DISABLED": value}), value)
        self.assertFalse(worker.disabled({}))

    def test_a_real_profile_is_eligible_and_a_disabled_or_fake_one_is_not(self):
        self.assertTrue(worker.eligible(SimpleNamespace(id=3, enabled=True)))
        self.assertFalse(worker.eligible(SimpleNamespace(id=3, enabled=False)))
        # A fake whose id is not a row is never polled against the real table.
        self.assertFalse(worker.eligible(SimpleNamespace(id=worker.profile_key, enabled=True)))

    def test_the_lock_key_names_one_profile(self):
        self.assertEqual(worker.profile_key(SimpleNamespace(id=4, name="A", folder="INBOX")),
                         (4, "A", "INBOX"))

    def test_the_purge_runs_once_a_day(self):
        asyncio.run(self._purge())

    async def _purge(self):
        state = SimpleNamespace(db=object())
        now = datetime(2026, 12, 19, 12, tzinfo=UTC)

        with patch.object(store, "purge", new=AsyncMock(return_value=0)) as called:
            first = await worker.purge_due(state, None, now)
            second = await worker.purge_due(state, first, now + timedelta(hours=1))
            third = await worker.purge_due(state, second, now + worker.PURGE_EVERY)
        self.assertEqual(called.await_count, 2)
        self.assertEqual(first, second)
        self.assertEqual(third, now + 2 * worker.PURGE_EVERY)


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class WorkerFixture(unittest.IsolatedAsyncioTestCase):
    """One person with one or more IMAP accounts and a few profiles per test, swept up afterwards."""

    async def asyncSetUp(self):
        llm.resting.clear()
        usage._calls.clear()
        usage._requests.clear()
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.box = SecretBox(Fernet.generate_key().decode())
        self.prefix = f"mailtriage-worker-{uuid4().hex[:8]}"
        self.person = self.prefix
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM jobs WHERE owner LIKE :prefix"), {"prefix": f"{self.prefix}%"})
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE :prefix"), {"prefix": f"{self.prefix}%"})
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:key, 'Worker Fixture', 'adult', 'Europe/Copenhagen')"),
                {"key": self.person})
            self.account_id = await connection.scalar(text("""
                INSERT INTO person_accounts (person_key, kind, label, config, secret)
                VALUES (:person, 'imap', 'Fixture',
                        '{"host": "imap.example", "username": "me@example.dk"}', :secret)
                RETURNING id
            """), {"person": self.person, "secret": self.box.encrypt(PASSWORD)})
        self.addAsyncCleanup(self.remove_fixture)

    async def asyncTearDown(self):
        llm.resting.clear()
        usage._calls.clear()
        usage._requests.clear()

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            for person in await self._people():
                await connection.execute(
                    text("DELETE FROM mail_triage_profiles WHERE person_key = :p"), {"p": person})
                await connection.execute(
                    text("DELETE FROM person_accounts WHERE person_key = :p"), {"p": person})
                await connection.execute(text("DELETE FROM jobs WHERE owner = :p"), {"p": person})
                await connection.execute(text("DELETE FROM people WHERE key = :p"), {"p": person})

    async def _people(self):
        async with self.engine.connect() as connection:
            rows = await connection.execute(
                text("SELECT key FROM people WHERE key LIKE :prefix"),
                {"prefix": f"{self.prefix}%"})
            return [row[0] for row in rows]

    async def profile(self, name: str, *, person: str | None = None, account: int | None = None,
                      **overrides):
        data = ProfileCreate(account_id=account or self.account_id, name=name,
                             dry_run=overrides.pop("dry_run", True), **overrides)
        return await store.create_profile(self.engine, person or self.person, data,
                                          created_by="tester")

    async def account(self, label: str, *, port: int = 1993) -> int:
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO person_accounts (person_key, kind, label, config, secret)
                VALUES (:person, 'imap', :label, CAST(:config AS jsonb), :secret)
                RETURNING id
            """), {"person": self.person, "label": label,
                   "config": json.dumps({"host": HOST, "username": USER, "port": port}),
                   "secret": self.box.encrypt(PASSWORD)})

    async def item(self, profile_id: int, uid: int) -> int:
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO mail_triage_items (profile_id, uidvalidity, uid, state, attempts,
                    from_addr, from_name, subject, message_id, body_excerpt)
                VALUES (:profile, :uidvalidity, :uid, 'new', 0, 'sender@example.dk', 'Sender',
                        :subject, :message_id, 'Shall we meet at 15:00?')
                RETURNING id
            """), {"profile": profile_id, "uidvalidity": UIDVALIDITY, "uid": uid,
                   "subject": f"Worker message {uid}",
                   "message_id": f"<worker-{uid}@example.dk>"})

    async def row(self, item_id: int) -> dict:
        async with self.engine.connect() as connection:
            return dict((await connection.execute(
                text("SELECT * FROM mail_triage_items WHERE id = :id"), {"id": item_id})
            ).mappings().one())

def box_for(*uids: int, uidvalidity: int = UIDVALIDITY) -> FakeMailbox:
    return FakeMailbox({uid: message(uid) for uid in uids}, unseen=set(uids),
                       uidvalidity=uidvalidity, uidnext=max(uids, default=0) + 1)


@contextmanager
def fake_imap_router(boxes: dict[int, FakeMailbox]):
    """Patch imaplib so each connection reaches the fake mailbox on its account's port.

    ``test_mail.fake_imap`` patches one mailbox for every connection. Two profiles with two
    accounts need the fake server chosen per connection; the account's saved port selects it.
    """

    def server(secure: bool):
        connections = {port: box.server(secure=secure) for port, box in boxes.items()}

        class Routing:
            error = imaplib.IMAP4.error

            def __init__(self, host, port=None, timeout=None):
                if port not in connections:
                    raise OSError(f"no fake mailbox on port {port}")
                self._connection = connections[port](host, port, timeout)

            def __getattr__(self, name):
                return getattr(self._connection, name)

        return Routing

    with mock.patch("imaplib.IMAP4_SSL", server(True)), \
            mock.patch("imaplib.IMAP4", server(False)):
        yield boxes


class TickTests(WorkerFixture):
    async def test_a_tick_processes_two_items_and_marks_them_read(self):
        first = await self.profile("One", dry_run=False)
        second_account = await self.account("Second")
        second = await self.profile("Two", account=second_account, dry_run=False)
        one = await self.item(first.id, 1)
        two = await self.item(second.id, 2)
        boxes = {993: box_for(1), 1993: box_for(2)}
        model = Model([dict(DISMISSAL), dict(DISMISSAL)])
        state = state_of(self.engine, self.box, model)
        self.addAsyncCleanup(state.client.aclose)

        with fake_imap_router(boxes):
            processed = await worker.tick(state)

        self.assertEqual(processed, 2)
        self.assertEqual(model.calls, 2)
        for item_id, box, uid in ((one, boxes[993], 1), (two, boxes[1993], 2)):
            row = await self.row(item_id)
            self.assertEqual(row["state"], "done", item_id)
            self.assertEqual(row["action"], "marked_read", item_id)
            self.assertEqual(box.stores, [(str(uid), "+FLAGS.SILENT (\\Seen)")], item_id)

    async def test_one_bad_mailbox_does_not_stop_another_and_nothing_secret_is_logged(self):
        broken = await self.profile("Broken", dry_run=False)
        healthy_account = await self.account("Healthy")
        healthy = await self.profile("Healthy", account=healthy_account, dry_run=False)
        broken_item = await self.item(broken.id, 10)
        good = await self.item(healthy.id, 11)
        boxes = {993: FakeMailbox(refuse="connect", uidvalidity=UIDVALIDITY, uidnext=11),
                 1993: box_for(11)}
        model = Model([dict(DISMISSAL)])
        state = state_of(self.engine, self.box, model)
        self.addAsyncCleanup(state.client.aclose)

        async def poll(engine, box, profile):
            if profile.name == "Broken":
                raise RuntimeError("imap is angry: Private subject line")
            return await real_poll(engine, box, profile)

        real_poll = worker.poller.poll
        records: list[logging.LogRecord] = []

        class Collect(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler = Collect()
        log = logging.getLogger("biflok.mailtriage.worker")
        log.addHandler(handler)
        level = log.level
        log.setLevel(logging.DEBUG)
        self.addCleanup(log.removeHandler, handler)
        self.addCleanup(log.setLevel, level)

        with patch.object(worker.poller, "poll", poll), fake_imap_router(boxes):
            processed = await worker.tick(state)

        self.assertEqual(processed, 2)
        self.assertEqual(model.calls, 1)
        self.assertEqual((await self.row(good))["state"], "done")
        self.assertEqual((await self.row(broken_item))["state"], "retry_wait")
        self.assertIn("Mail triage could not poll a profile",
                      [record.getMessage() for record in records])
        for record in records:
            logged = record.getMessage() + json.dumps(
                {k: v for k, v in record.__dict__.items() if isinstance(v, (str, int, bool))})
            self.assertNotIn("Private subject line", logged)
            self.assertNotIn("Worker message", logged)
            self.assertNotIn(PASSWORD, logged)


class LoopTests(WorkerFixture):
    async def test_stopping_ends_the_loop_within_a_second(self):
        stopping = asyncio.Event()

        async def tick(state, *, lock=None):
            return 0

        with patch.object(worker, "tick", tick), patch.object(worker, "TICK_SECONDS", 60):
            task = asyncio.create_task(worker.run(self.engine, stopping, SimpleNamespace(db=None)))
            await asyncio.sleep(0.05)
            started = asyncio.get_running_loop().time()
            stopping.set()
            await asyncio.wait_for(task, timeout=1)
            elapsed = asyncio.get_running_loop().time() - started
        self.assertLess(elapsed, 1)

    async def test_the_kill_switch_returns_without_touching_the_database(self):
        reached: list[str] = []
        called: list[object] = []

        class Engine:
            def __getattr__(self, name):
                reached.append(name)
                raise AssertionError("the kill switch must not touch the database")

        async def tick(state, *, lock=None):
            called.append(state)
            return 0

        with patch.dict(os.environ, {"BIFLOK_MAILTRIAGE_DISABLED": "true"}, clear=False), \
                patch.object(worker, "tick", tick):
            await asyncio.wait_for(
                worker.run(Engine(), asyncio.Event(), SimpleNamespace(db=Engine())), 1)
        self.assertEqual(called, [])
        self.assertEqual(reached, [])

    async def test_max_per_tick_caps_the_items_one_tick_runs(self):
        profile = await self.profile("Many", dry_run=False)
        items = [await self.item(profile.id, uid) for uid in range(100, 100 + MAX_PER_TICK + 2)]
        ran: list[int] = []

        async def process(state, item_id):
            ran.append(item_id)

        state = state_of(self.engine, self.box, Model([]))
        self.addAsyncCleanup(state.client.aclose)
        boxes = {993: FakeMailbox(
            {}, unseen=set(), uidvalidity=UIDVALIDITY, uidnext=1)}
        with patch.object(worker.processor, "process", process), fake_imap_router(boxes):
            await worker.tick(state)

        self.assertEqual(MAX_PER_TICK, 10)
        self.assertEqual(len(items), MAX_PER_TICK + 2)
        self.assertEqual(len(ran), MAX_PER_TICK)

    async def test_the_profile_lock_prevents_overlap(self):
        profile = await self.profile("Serial", dry_run=False)
        await self.item(profile.id, 200)
        await self.item(profile.id, 201)
        active = 0
        overlaps: list[int] = []

        async def process(state, item_id):
            nonlocal active
            active += 1
            if active > 1:
                overlaps.append(item_id)
            await asyncio.sleep(0.01)
            active -= 1

        state = state_of(self.engine, self.box, Model([]))
        self.addAsyncCleanup(state.client.aclose)
        with patch.object(worker.processor, "process", process):
            ran = await worker.process_tick(state, [profile])

        self.assertEqual(ran, 2)
        self.assertEqual(overlaps, [])

    async def test_the_tick_lock_waits_for_a_running_round(self):
        rounds: list[int] = []

        async def slow_due(state, now):
            await asyncio.sleep(0.05)
            return []

        state = state_of(self.engine, self.box, Model([]))
        self.addAsyncCleanup(state.client.aclose)
        lock = asyncio.Lock()
        with patch.object(worker, "due_profiles_tick", slow_due), \
                patch.object(worker, "refresh_tick", _count(rounds)), \
                patch.object(store, "purge", _async_zero):
            await asyncio.gather(worker.tick(state, lock=lock), worker.tick(state, lock=lock))

        self.assertEqual(len(rounds), 2)

    async def test_a_tick_purges_on_the_first_round_and_once_a_day_after(self):
        profile = await self.profile("House", dry_run=False)
        stale = await self.item(profile.id, 300)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET created_at = now() - interval '400 days' WHERE id = :id
            """), {"id": stale})
            await connection.execute(text(
                "UPDATE mail_triage_profiles SET retention_days = 7 WHERE id = :id"),
                {"id": profile.id})
        state = state_of(self.engine, self.box, Model([]))
        self.addAsyncCleanup(state.client.aclose)
        boxes = {993: FakeMailbox(
            {}, unseen=set(), uidvalidity=UIDVALIDITY, uidnext=1)}

        with patch.object(store, "purge", wraps=store.purge) as purge, \
                fake_imap_router(boxes):
            await worker.tick(state)
            await worker.tick(state)

        self.assertEqual(purge.await_count, 1)
        async with self.engine.connect() as connection:
            exists = await connection.scalar(
                text("SELECT id FROM mail_triage_items WHERE id = :id"), {"id": stale})
        self.assertIsNone(exists)


def _count(sink):
    async def refresh(state):
        sink.append(state)

    return refresh


async def _async_zero(*args, **kwargs):
    return 0


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class RunWorkerTests(unittest.IsolatedAsyncioTestCase):
    """``run_worker`` starts the Postmaster beside the other standing tasks and cancels it."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"mailtriage-worker-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:key, 'Worker Fixture', 'adult', 'Europe/Copenhagen')"),
                {"key": self.person})
        self.addAsyncCleanup(self._remove)

    async def _remove(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner = :person"),
                                     {"person": self.person})
            await connection.execute(text("DELETE FROM people WHERE key = :person"),
                                     {"person": self.person})

    async def test_run_worker_starts_and_cancels_the_mailtriage_task(self):
        started = asyncio.Event()
        cancelled: list[bool] = []

        async def mailtriage_run(engine, stopping, state):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        async def finish(*args, **kwargs):
            await started.wait()

        async def noop(*args, **kwargs):
            return None

        async def stop_when_started(engine, stopping_event, *, state=None):
            await started.wait()
            stopping_event.set()

        environment = {
            "BIFLOK_API_KEY": "fixture",
            "BIFLOK_PRIMARY_URL": PRIMARY_URL,
            "BIFLOK_PRIMARY_MODEL": "primary-model",
        }
        with patch.object(jobs, "resolve_environment", lambda *a, **k: environment), \
                patch.object(jobs, "database_url", database_url), \
                patch.object(jobs, "create_async_engine", lambda *a, **k: self.engine), \
                patch.object(jobs, "seed_bees", noop), \
                patch.object(jobs, "seed_agents", noop), \
                patch.object(jobs, "runner_dispatcher", _no_dispatcher), \
                patch.object(jobs, "proactive", SimpleNamespace(run=stop_when_started)), \
                patch("biflok.mailtriage.run", mailtriage_run), \
                patch("biflok.matrix_research.run", finish), \
                patch("biflok.research.worker.run", finish), \
                patch.object(jobs, "learning", SimpleNamespace(run=finish)), \
                patch.object(jobs, "EpisodeLoop", _Loop), \
                patch.object(jobs, "persona_reflection", SimpleNamespace(
                    ReflectionLoop=_Loop)), \
                patch.object(jobs, "turn_labels", SimpleNamespace(LabelExportLoop=_Loop)), \
                patch.object(jobs, "usage", SimpleNamespace(flush_periodically=finish)), \
                patch.object(jobs, "NotificationLoop", _Closable), \
                patch.object(jobs, "CurationLoop", _Closable), \
                patch.object(jobs, "JobQueue", _Queue), \
                patch.object(jobs, "refresh_watch_models", finish), \
                patch("biflok.hive.runner.reconcile_unfinished_runs", noop):
            await asyncio.wait_for(jobs.run_worker(), timeout=15)

        self.assertTrue(started.is_set())
        self.assertEqual(cancelled, [True])


async def _no_dispatcher(engine):
    return None, None


class _Loop:
    def __init__(self, *args, **kwargs):
        pass

    async def embedding(self):
        return None

    async def run(self, *args, **kwargs):
        return None

    async def close(self):
        return None


class _Closable(_Loop):
    async def run_once(self):
        return None


class _Queue:
    def __init__(self, *args, **kwargs):
        pass

    async def claim(self, *, lease_seconds: int = 30):
        return None

    async def deliver(self, lease):
        return False
