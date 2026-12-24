"""MT-14: one item through claim, extract, rules, classify, act, notify and retry.

Every IMAP call is ``test_mail.py``'s :class:`FakeMailbox` through ``fake_imap`` and every model
call is an ``httpx.MockTransport`` on ``state.client``, so no test reaches a real mailbox, channel
or endpoint. The mailbox itself is opened through the profile's saved account with a real
:class:`SecretBox`, exactly as the worker opens it. Each test proves the exact number of ``STORE``
commands the fake server saw: the one write of 06 §6.2 is always at most one
``+FLAGS.SILENT (\\Seen)`` on the item's own UID.
"""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_mail import FakeMailbox, collected_logs, fake_imap

from biflok import llm, mail, notify, usage
from biflok.accounts import AccountStore, NewAccount
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.mailtriage import classifier, images, notifier, processor, store
from biflok.mailtriage.models import Profile, ProfileCreate
from biflok.settings_store import SecretBox

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
UIDVALIDITY = 700_100
UID = 5
HOST = "imap.example"
USER = "me@example.dk"
PASSWORD = "fixture-mail-app-password"
PRIMARY_URL = "http://primary.test/v1"

MESSAGE = (
    "Date: Mon, 15 Dec 2026 09:05:00 +0100\r\n"
    "From: Ann Person <ann@friend.example>\r\n"
    "To: me@example.dk\r\n"
    "Subject: Lunch today?\r\n"
    "Message-ID: <processor-5@example.dk>\r\n"
    "MIME-Version: 1.0\r\n"
    "Content-Type: text/plain; charset=utf-8\r\n"
    "\r\n"
    "Shall we meet at 15:00?\r\n"
)
HTML_MESSAGE = (
    "Date: Mon, 15 Dec 2026 09:05:00 +0100\r\n"
    "From: Shop <shop@example.dk>\r\n"
    "To: me@example.dk\r\n"
    "Subject: Offer today\r\n"
    "Message-ID: <processor-html@example.dk>\r\n"
    "MIME-Version: 1.0\r\n"
    "Content-Type: text/html; charset=utf-8\r\n"
    "\r\n"
    "<html><body><p>Today only</p>"
    '<img src="https://93.184.216.34/big.png" width="600" height="400" alt="Offer">'
    "</body></html>\r\n"
)

IMPORTANT = {
    "important": True,
    "confidence": 0.93,
    "category": "personal",
    "reason": "A friend asks about lunch today.",
    "notification": "Ann asks about lunch today.",
    "suspicious": False,
}
DISMISSAL = {
    "important": False,
    "confidence": 0.92,
    "category": "marketing",
    "reason": "A routine newsletter.",
    "notification": "",
}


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


class Model:
    """A fake endpoint: answers what the test queued and counts its requests."""

    def __init__(self, answers: list) -> None:
        self.answers = list(answers)
        self.calls = 0

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        value = self.answers.pop(0) if self.answers else 500
        if isinstance(value, int):
            return httpx.Response(value, text="refused")
        content = value if isinstance(value, str) else json.dumps(value)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": content},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 15},
        })


def writes(mailbox: FakeMailbox) -> list[tuple]:
    """Every command the fake server saw that could change the mailbox."""
    verbs = {"STORE", "EXPUNGE", "MOVE", "COPY", "DELETE", "APPEND", "CREATE", "RENAME", "SUBSCRIBE"}
    return [call for call in mailbox.calls if call[0] == "uid" and str(call[1]).upper() in verbs]


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class ProcessorFixture(unittest.IsolatedAsyncioTestCase):
    """One person, one IMAP account and one profile per test, swept up afterwards."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"mailtriage-processor-{uuid4().hex[:8]}"
        self.box = SecretBox(Fernet.generate_key().decode())
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM jobs WHERE owner LIKE :prefix"),
                {"prefix": "mailtriage-processor-%"})
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE :prefix"),
                {"prefix": "mailtriage-processor-%"})
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:key, 'Processor Fixture', 'adult', 'Europe/Copenhagen')"),
                {"key": self.person})
        account = await AccountStore(self.engine, self.box).create(NewAccount(
            person_key=self.person, kind="imap", label="Fixture",
            config={"host": HOST, "username": USER}, secret=PASSWORD,
        ))
        self.account_id = account.id
        self.addAsyncCleanup(self.remove_fixture)

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM mail_triage_profiles WHERE person_key = :person"),
                {"person": self.person})
            await connection.execute(
                text("DELETE FROM person_accounts WHERE person_key = :person"),
                {"person": self.person})
            await connection.execute(text("DELETE FROM people WHERE key = :person"),
                                     {"person": self.person})
            await connection.execute(text("DELETE FROM jobs WHERE owner = :person"),
                                     {"person": self.person})

    async def profile(self, **overrides):
        data = ProfileCreate(account_id=self.account_id, name="Personal mail", **overrides)
        return await store.create_profile(self.engine, self.person, data, created_by="tester")

    async def state(self, primary: Model, *, http_client=None) -> SimpleNamespace:
        """The processor's state: DB, model client, settings, real SecretBox, optional HTTP."""
        settings = Settings(
            api_key="fixture",
            primary=Backend(url=PRIMARY_URL, model="primary-model"),
        )
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(primary.answer), trust_env=False)
        self.addAsyncCleanup(client.aclose)
        if http_client is not None:
            self.addAsyncCleanup(http_client.aclose)
        return SimpleNamespace(
            db=self.engine,
            client=client,
            settings=settings,
            model_overrides=None,
            model_role_endpoints=None,
            primary=primary,
            fallback=None,
            http_client=http_client,
            secret_box=self.box,
        )

    async def item(self, profile_id: int, *, state: str = "new", uid: int = UID, **values) -> int:
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO mail_triage_items (profile_id, uidvalidity, uid, state, attempts,
                    from_addr, from_name, subject, message_id)
                VALUES (:profile, :uidvalidity, :uid, :state, 0, '<ann@example.dk>', 'Ann Person',
                    'Lunch today?', '<processor-5@example.dk>')
                RETURNING id
            """), {"profile": profile_id, "uidvalidity": UIDVALIDITY, "uid": uid, "state": state})

    async def row(self, item_id: int) -> dict:
        async with self.engine.connect() as connection:
            row = (await connection.execute(
                text("SELECT * FROM mail_triage_items WHERE id = :id"), {"id": item_id})
            ).mappings().one()
            return dict(row)

    async def events(self, profile_id: int, kind: str | None = None) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT item_id, kind, detail FROM mail_triage_events
                WHERE profile_id = :profile AND (CAST(:kind AS text) IS NULL OR kind = :kind)
                ORDER BY id
            """), {"profile": profile_id, "kind": kind})
            return [dict(row) for row in rows.mappings()]

    async def decisions(self, item_id: int) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(
                text("SELECT kind, applied, important FROM mail_triage_decisions WHERE item_id = :id"),
                {"id": item_id})
            return [dict(row) for row in rows.mappings()]

    async def jobs(self) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT id, kind, message, status, notify_status, idempotency_key FROM jobs
                WHERE owner = :owner ORDER BY id
            """), {"owner": self.person})
            return [dict(row) for row in rows.mappings()]

    async def deliver(self, job_id: int, notify_status: str, attempts: int | None = None):
        """Make the job look delivered (or failed) on a channel, as notify.record leaves it.

        A ``failed`` outcome defaults to notify's attempts spent, so it is final.
        """
        if attempts is None:
            attempts = notify.MAX_ATTEMPTS if notify_status == "failed" else 1
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE jobs SET status = 'delivered', delivered_at = now(),
                    notify_status = :status, notify_channel = 'matrix', notified_at = now(),
                    notify_attempts = :attempts
                WHERE id = :id
            """), {"status": notify_status, "id": job_id, "attempts": attempts})

    async def make_due(self, item_id: int):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE mail_triage_items SET retry_at = now() - interval '1 second' WHERE id = :id"),
                {"id": item_id})


def mailbox_of(message: str = MESSAGE, *, unseen: bool = True, uidvalidity: int = UIDVALIDITY):
    return FakeMailbox({UID: message}, unseen={UID} if unseen else set(),
                       uidvalidity=uidvalidity, uidnext=UID + 1)


class NotImportantTests(ProcessorFixture):
    async def test_a_dismissal_is_marked_read_once_and_queues_nothing(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([DISMISSAL])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)

        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "marked_read"))
        self.assertFalse(row["important"])
        self.assertIsNone(row["job_id"])
        self.assertIsNone(row["retry_phase"])
        self.assertIsNotNone(row["finished_at"])
        self.assertEqual(mailbox.stores, [(str(UID), "+FLAGS.SILENT (\\Seen)")])
        self.assertEqual(writes(mailbox), [
            ("uid", "STORE", str(UID), "+FLAGS.SILENT (\\Seen)")])
        self.assertNotIn(UID, mailbox.unseen)
        self.assertEqual(await self.jobs(), [])
        self.assertEqual(await self.decisions(item_id),
                         [{"kind": "initial", "applied": True, "important": False}])
        self.assertEqual(primary.calls, 1)
        self.assertEqual([event["kind"] for event in await self.events(profile.id)],
                         ["claimed", "extracted", "model_called", "classified", "marked_read"])
        # The full message is a PEEK; the flag read and action never alter another message.
        self.assertIn((UID, "(BODY.PEEK[])"), mailbox.fetched)
        self.assertIn((UID, "(FLAGS)"), mailbox.fetched)

    async def test_the_body_is_saved_and_the_decision_is_in_the_history(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        state = await self.state(Model([DISMISSAL]))
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertIn("Shall we meet at 15:00?", row["body_excerpt"])
        self.assertEqual(row["body_source"], "text_plain")
        self.assertEqual(row["to_addr"], "me@example.dk")
        self.assertEqual(row["model_name"], "primary-model")
        self.assertTrue(row["from_addr"])
        self.assertEqual(len(await self.decisions(item_id)), 1)


class ImportantTests(ProcessorFixture):
    async def test_an_alert_is_queued_and_read_waits_for_delivery(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([IMPORTANT])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
            row = await self.row(item_id)
            jobs = await self.jobs()
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0]["kind"], "mail_alert")
            self.assertEqual(jobs[0]["message"], "Ann asks about lunch today.")
            self.assertEqual(str(jobs[0]["idempotency_key"]),
                             str(notifier.alert_key(profile.id, UIDVALIDITY, UID, "alert")))
            self.assertEqual(row["job_id"], jobs[0]["id"])
            self.assertEqual((row["state"], row["action"]), ("done", "none"))
            self.assertEqual((row["important"], row["decided_by"]), (True, "model"))
            self.assertEqual(writes(mailbox), [])
            self.assertIn(UID, mailbox.unseen)

            # A pending alert changes nothing and writes nothing.
            await processor.refresh_alerts(state)
            pending = await self.row(item_id)
            self.assertEqual(pending["action"], "none")
            self.assertEqual(pending["notify_detail"].get("outcome"), None)
            self.assertEqual(writes(mailbox), [])
            self.assertEqual(await self.events(profile.id, "notified"), [])

            await self.deliver(jobs[0]["id"], "sent")
            await processor.refresh_alerts(state)
            after = await self.row(item_id)
            self.assertEqual(after["action"], "notified")
            self.assertEqual(mailbox.stores, [(str(UID), "+FLAGS.SILENT (\\Seen)")])
            self.assertNotIn(UID, mailbox.unseen)
            self.assertEqual(after["notify_detail"]["outcome"], "sent")
            notified = await self.events(profile.id, "notified")
            self.assertEqual(len(notified), 1)
            self.assertTrue(notified[0]["detail"]["read"])

            # A second pass writes nothing more: the action already settled.
            await processor.refresh_alerts(state)
            self.assertEqual(len(mailbox.stores), 1)
            self.assertEqual(len(await self.events(profile.id, "notified")), 1)
        self.assertEqual(primary.calls, 1)
        self.assertEqual((await self.decisions(item_id))[0]["important"], True)

    async def test_an_alert_that_fails_on_every_channel_leaves_the_message_unread(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        state = await self.state(Model([IMPORTANT]))
        with fake_imap(mailbox):
            await processor.process(state, item_id)
            job = (await self.jobs())[0]
            await self.deliver(job["id"], "failed")
            await processor.refresh_alerts(state)
            row = await self.row(item_id)
            self.assertEqual(row["action"], "notified_failed")
            self.assertEqual(row["notify_detail"]["outcome"], "failed")
            self.assertEqual(mailbox.stores, [])
            self.assertEqual(writes(mailbox), [])
            self.assertIn(UID, mailbox.unseen)
            failed = await self.events(profile.id, "notify_failed")
            self.assertEqual(len(failed), 1)
            await processor.refresh_alerts(state)
            self.assertEqual(len(await self.events(profile.id, "notify_failed")), 1)

    async def test_a_cancelled_alert_is_a_failed_alert(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        state = await self.state(Model([IMPORTANT]))
        with fake_imap(mailbox):
            await processor.process(state, item_id)
            job = (await self.jobs())[0]
            async with self.engine.begin() as connection:
                await connection.execute(
                    text("UPDATE jobs SET status = 'cancelled' WHERE id = :id"),
                    {"id": job["id"]})
            await processor.refresh_alerts(state)
        row = await self.row(item_id)
        self.assertEqual(row["action"], "notified_failed")
        self.assertEqual(writes(mailbox), [])
        self.assertIn(UID, mailbox.unseen)
        failed = await self.events(profile.id, "notify_failed")
        self.assertEqual(failed[0]["detail"]["job_status"], "cancelled")

    async def test_with_mark_important_read_off_the_message_never_loses_its_unread_flag(self):
        profile = await self.profile(dry_run=False, mark_important_read=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        state = await self.state(Model([IMPORTANT]))
        with fake_imap(mailbox):
            await processor.process(state, item_id)
            job = (await self.jobs())[0]
            await self.deliver(job["id"], "sent")
            await processor.refresh_alerts(state)
        row = await self.row(item_id)
        self.assertEqual(row["action"], "notified")
        self.assertEqual(writes(mailbox), [])
        self.assertEqual(mailbox.stores, [])
        self.assertIn(UID, mailbox.unseen)
        notified = await self.events(profile.id, "notified")
        self.assertEqual(len(notified), 1)
        self.assertFalse(notified[0]["detail"]["read"])

    async def test_a_dry_run_neither_writes_nor_queues(self):
        profile = await self.profile()  # dry_run defaults to true
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([IMPORTANT])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "dry_run"))
        self.assertIsNone(row["job_id"])
        self.assertEqual(await self.jobs(), [])
        self.assertEqual(writes(mailbox), [])
        self.assertIn(UID, mailbox.unseen)
        self.assertEqual(primary.calls, 1)

    async def test_a_dismissed_message_in_a_dry_run_is_also_left_alone(self):
        profile = await self.profile()  # dry_run
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        state = await self.state(Model([DISMISSAL]))
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        self.assertEqual((await self.row(item_id))["action"], "dry_run")
        self.assertEqual(writes(mailbox), [])
        self.assertIn(UID, mailbox.unseen)


class FailureTests(ProcessorFixture):
    async def test_a_model_that_never_answers_defers_once_and_leaves_the_message_unread(self):
        profile = await self.profile(dry_run=False, max_attempts=12)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([])  # every call answers 500
        state = await self.state(primary)
        with fake_imap(mailbox):
            for attempt in range(1, 13):
                if attempt > 1:
                    await self.make_due(item_id)
                await processor.process(state, item_id)
                row = await self.row(item_id)
                self.assertEqual(row["attempts"], attempt)
                self.assertEqual(writes(mailbox), [])
                if attempt < 12:
                    self.assertEqual(row["state"], "retry_wait")
                    self.assertEqual(row["retry_phase"], "classify")
                    self.assertTrue(row["last_error"])
                    self.assertIn(UID, mailbox.unseen)
        row = await self.row(item_id)
        self.assertEqual(row["state"], "deferred")
        self.assertEqual(row["attempts"], 12)
        self.assertIsNone(row["retry_phase"])
        self.assertEqual(writes(mailbox), [])
        self.assertIn(UID, mailbox.unseen)
        self.assertEqual(primary.calls, 12)
        jobs = await self.jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["kind"], "mail_alert")
        self.assertIn("needs manual review", jobs[0]["message"])
        self.assertIn("after 12 attempts", jobs[0]["message"])
        self.assertEqual(str(jobs[0]["idempotency_key"]),
                         str(notifier.alert_key(profile.id, UIDVALIDITY, UID, "failure")))
        self.assertEqual(len(await self.events(profile.id, "deferred")), 1)
        self.assertEqual(len(await self.events(profile.id, "retry_scheduled")), 11)

    async def test_an_act_failure_waits_and_retries_without_a_second_model_call(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([DISMISSAL])
        state = await self.state(primary)
        with fake_imap(mailbox):
            mailbox.refuse = "store"
            await processor.process(state, item_id)
            row = await self.row(item_id)
            self.assertEqual(row["state"], "retry_wait")
            self.assertEqual(row["retry_phase"], "act")
            self.assertIsNotNone(row["retry_at"])
            self.assertTrue(row["last_error"])
            self.assertEqual(primary.calls, 1)
            self.assertIn(UID, mailbox.unseen)
            attempted = len(mailbox.stores)

            mailbox.refuse = None
            await self.make_due(item_id)
            await processor.process(state, item_id)
        self.assertEqual(primary.calls, 1, "the act retry must not classify again")
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "marked_read"))
        self.assertIsNone(row["retry_phase"])
        self.assertEqual(len(mailbox.stores), attempted + 1)
        self.assertEqual(mailbox.stores[-1], (str(UID), "+FLAGS.SILENT (\\Seen)"))
        self.assertNotIn(UID, mailbox.unseen)
        self.assertEqual(len(await self.decisions(item_id)), 1)

    async def test_a_failed_alert_queue_retries_notify_without_a_second_model_call(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([IMPORTANT])
        state = await self.state(primary)
        real = notifier.queue_alert
        calls = {"n": 0}

        async def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("queue unavailable")
            return await real(*args, **kwargs)

        with patch.object(notifier, "queue_alert", flaky), fake_imap(mailbox):
            await processor.process(state, item_id)
            row = await self.row(item_id)
            self.assertEqual(row["state"], "retry_wait")
            self.assertEqual(row["retry_phase"], "notify")
            self.assertEqual(row["attempts"], 1)
            self.assertEqual(primary.calls, 1)
            self.assertEqual(await self.jobs(), [])
            self.assertEqual(writes(mailbox), [])

            await self.make_due(item_id)
            await processor.process(state, item_id)
            row = await self.row(item_id)
            self.assertEqual((row["state"], row["action"]), ("done", "none"))
            self.assertIsNone(row["retry_phase"])
            self.assertEqual(primary.calls, 1)
            self.assertEqual(len(await self.jobs()), 1)
            self.assertEqual(writes(mailbox), [])


class SkipTests(ProcessorFixture):
    async def test_a_message_already_read_is_skipped_without_a_model_call(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of(unseen=False)
        primary = Model([IMPORTANT])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["skip_reason"]), ("skipped", "already_read"))
        self.assertEqual(primary.calls, 0)
        self.assertEqual(writes(mailbox), [])
        self.assertEqual(await self.jobs(), [])
        skipped = await self.events(profile.id, "skipped")
        self.assertEqual(skipped[0]["detail"]["reason"], "already_read")
        self.assertFalse([event for event in await self.events(profile.id)
                          if event["kind"] == "model_called"])

    async def test_a_vanished_message_is_skipped_as_gone(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, uid=999)
        mailbox = mailbox_of()
        primary = Model([IMPORTANT])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["skip_reason"]), ("skipped", "message_gone"))
        self.assertEqual(primary.calls, 0)
        self.assertEqual(writes(mailbox), [])
        self.assertEqual(await self.jobs(), [])

    async def test_a_changed_uidvalidity_skips_instead_of_writing(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of(uidvalidity=UIDVALIDITY + 1)
        primary = Model([DISMISSAL])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["skip_reason"]), ("skipped", "uidvalidity_changed"))
        self.assertEqual(primary.calls, 1)
        self.assertEqual(writes(mailbox), [])
        self.assertIn(UID, mailbox.unseen)
        skipped = await self.events(profile.id, "skipped")
        self.assertEqual(skipped[0]["detail"]["reason"], "uidvalidity_changed")


class RuleTests(ProcessorFixture):
    async def test_a_not_important_rule_skips_the_model_and_first_match_wins(self):
        profile = await self.profile(dry_run=False, rules=[
            {"match": {"from": "ann@friend.example"}, "then": "not_important"},
            {"match": {"from": "*@friend.example"}, "then": "important"},
        ])
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([IMPORTANT])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "marked_read"))
        self.assertEqual((row["important"], row["decided_by"]), (False, "rule:0"))
        self.assertIn("Matched your rule: from ann@friend.example", row["reason"])
        self.assertIsNone(row["job_id"])
        self.assertEqual(primary.calls, 0)
        self.assertEqual(mailbox.stores, [(str(UID), "+FLAGS.SILENT (\\Seen)")])
        self.assertEqual(await self.jobs(), [])
        self.assertEqual(await self.decisions(item_id),
                         [{"kind": "initial", "applied": True, "important": False}])
        matched = await self.events(profile.id, "rule_matched")
        self.assertEqual((matched[0]["detail"]["rule"], matched[0]["detail"]["then"]),
                         (0, "not_important"))
        self.assertEqual([event["kind"] for event in await self.events(profile.id)],
                         ["claimed", "extracted", "rule_matched", "classified", "marked_read"])

    async def test_an_important_rule_calls_the_model_only_for_the_alert_text(self):
        profile = await self.profile(dry_run=False, rules=[
            {"match": {"from": "*@friend.example"}, "then": "important"}])
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([{
            **IMPORTANT,
            "notification": "Ann asks about lunch today.",
        }])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
            row = await self.row(item_id)
            self.assertTrue(row["important"])
            self.assertEqual(row["decided_by"], "rule:0")
            self.assertIn("Matched your rule: from *@friend.example", row["reason"])
            self.assertEqual(row["notification"], "Ann asks about lunch today.")
            self.assertEqual(primary.calls, 1)
            self.assertEqual(writes(mailbox), [])
            jobs = await self.jobs()
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0]["message"], "Ann asks about lunch today.")
            await self.deliver(jobs[0]["id"], "sent")
            await processor.refresh_alerts(state)
        after = await self.row(item_id)
        self.assertEqual(after["action"], "notified")
        self.assertEqual(mailbox.stores, [(str(UID), "+FLAGS.SILENT (\\Seen)")])

    async def test_an_important_rule_falls_back_to_the_template_when_the_model_is_down(self):
        profile = await self.profile(dry_run=False, rules=[
            {"match": {"from": "*@friend.example"}, "then": "important"}])
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([])  # every call answers 500
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "none"))
        self.assertTrue(row["important"])
        self.assertEqual(row["decided_by"], "rule:0")
        self.assertIn("Email worth a look", row["notification"])
        self.assertEqual(primary.calls, 1)
        self.assertEqual(writes(mailbox), [])
        self.assertEqual(len(await self.jobs()), 1)
        self.assertEqual(len(await self.events(profile.id, "retry_scheduled")), 0)

    async def test_an_ask_model_rule_sends_the_message_on_to_the_model(self):
        profile = await self.profile(dry_run=False, rules=[
            {"match": {"from": "ann@friend.example"}, "then": "ask_model"}])
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([DISMISSAL])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "marked_read"))
        self.assertEqual((row["important"], row["decided_by"]), (False, "model"))
        self.assertEqual(primary.calls, 1)
        self.assertEqual(mailbox.stores, [(str(UID), "+FLAGS.SILENT (\\Seen)")])
        kinds = [event["kind"] for event in await self.events(profile.id)]
        self.assertEqual(kinds[:4], ["claimed", "extracted", "rule_matched", "model_called"])
        self.assertIn("classified", kinds)


class AlertRefreshTests(ProcessorFixture):
    async def test_an_item_with_no_alert_is_left_alone(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done")
        async with self.engine.begin() as connection:
            await connection.execute(
                text("UPDATE mail_triage_items SET action = 'marked_read' WHERE id = :id"),
                {"id": item_id})
        state = await self.state(Model([]))
        await processor.refresh_alerts(state)
        self.assertEqual(await self.events(profile.id), [])

    async def test_an_item_whose_action_already_matches_is_not_touched_again(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        state = await self.state(Model([IMPORTANT]))
        with fake_imap(mailbox):
            await processor.process(state, item_id)
            job = (await self.jobs())[0]
            await self.deliver(job["id"], "sent")
            async with self.engine.begin() as connection:
                await connection.execute(
                    text("UPDATE mail_triage_items SET action = 'notified' WHERE id = :id"),
                    {"id": item_id})
            await processor.refresh_alerts(state)
        self.assertEqual(writes(mailbox), [])
        self.assertEqual(await self.events(profile.id, "notified"), [])

    async def test_a_delivered_alert_after_a_uidvalidity_change_stays_unread(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        state = await self.state(Model([IMPORTANT]))
        with fake_imap(mailbox):
            await processor.process(state, item_id)
            job = (await self.jobs())[0]
            await self.deliver(job["id"], "sent")
            mailbox.uidvalidity = UIDVALIDITY + 1
            await processor.refresh_alerts(state)
        row = await self.row(item_id)
        self.assertEqual(row["action"], "notified")
        self.assertEqual(writes(mailbox), [])
        self.assertIn(UID, mailbox.unseen)
        notified = await self.events(profile.id, "notified")
        self.assertEqual(len(notified), 1)
        self.assertFalse(notified[0]["detail"]["read"])


class ImageTests(ProcessorFixture):
    async def test_fetched_pictures_are_summarised_on_the_item(self):
        profile = await self.profile(dry_run=False, fetch_images=True)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of(HTML_MESSAGE)

        async def fake_fetch(client, found, **kwargs):
            urls = [candidate.url for candidate in found]
            return (
                [SimpleNamespace(url="data:image/png;base64,AAAA")],
                {"sent": [{"n": 1, "host": "93.184.216.34", "alt": "Offer"}], "skipped": {}},
                {"bridged": 0},
            ) if urls else ([], {"sent": [], "skipped": {}}, {})

        with patch.object(images, "fetch_images", fake_fetch), fake_imap(mailbox):
            await processor.process(await self.state(Model([DISMISSAL])), item_id)
        row = await self.row(item_id)
        self.assertEqual(row["state"], "done")
        self.assertEqual(row["images"], {
            "sent": [{"n": 1, "host": "93.184.216.34", "alt": "Offer"}],
            "skipped": {},
        })

    async def test_a_picture_failure_never_fails_the_item(self):
        profile = await self.profile(dry_run=False, fetch_images=True)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of(HTML_MESSAGE)

        async def failing_fetch(client, found, **kwargs):
            raise RuntimeError("picture fetch failed")

        state = await self.state(Model([DISMISSAL]))
        with patch.object(images, "fetch_images", failing_fetch), fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "marked_read"))
        self.assertEqual(row["images"]["sent"], [])
        self.assertEqual(row["images"]["skipped"].get("fetch_failed"), 1)
        self.assertEqual(await self.events(profile.id, "retry_scheduled"), [])
        self.assertEqual(mailbox.stores, [(str(UID), "+FLAGS.SILENT (\\Seen)")])


class SafeLoggingTests(ProcessorFixture):
    async def test_nothing_logged_or_in_event_details_names_the_subject_or_password(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        state = await self.state(Model([DISMISSAL]))
        with collected_logs() as records, fake_imap(mailbox):
            await processor.process(state, item_id)
        logged = json.dumps([record.getMessage() for record in records] + [
            json.dumps(record.__dict__, default=str) for record in records])
        events = json.dumps([event["detail"] for event in await self.events(profile.id)])
        for value in (logged, events):
            self.assertNotIn("Lunch today?", value)
            self.assertNotIn("Shall we meet", value)
            self.assertNotIn("Ann Person", value)
        self.assertNotIn(PASSWORD, logged)


class QueueActivityTests(ProcessorFixture):
    async def test_a_retried_item_is_claimed_only_when_due(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET state = 'retry_wait', retry_phase = 'act',
                    retry_at = now() + interval '10 minutes' WHERE id = :id
            """), {"id": item_id})
        mailbox = mailbox_of()
        state = await self.state(Model([]))
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        # Not due: claim returns False, so not even the mailbox is touched.
        self.assertEqual((await self.row(item_id))["state"], "retry_wait")
        self.assertEqual(mailbox.calls, [])


class StrandedClassifiedTests(ProcessorFixture):
    async def test_a_classified_item_left_by_a_stopped_worker_resumes_at_act(self):
        # The decision was stored, then the worker stopped before act (CancelledError at
        # shutdown, or recording the failure failed). After 30 minutes it is reclaimed and
        # acted on without asking the model again.
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="classified")
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET important = false, notification = '',
                    attempts = 1, claimed_at = now() - interval '40 minutes',
                    updated_at = now() - interval '40 minutes'
                WHERE id = :id
            """), {"id": item_id})
        self.assertIn(item_id, await store.due_items(self.engine, 100))
        mailbox = mailbox_of()
        primary = Model([])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "marked_read"))
        self.assertEqual(primary.calls, 0)
        self.assertEqual(mailbox.stores, [(str(UID), "+FLAGS.SILENT (\\Seen)")])

    async def test_a_cancelled_act_leaves_an_item_that_is_later_reclaimed(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        primary = Model([DISMISSAL])
        state = await self.state(primary)

        async def cancelled(*args, **kwargs):
            raise asyncio.CancelledError

        with (fake_imap(mailbox), patch.object(processor, "_act", cancelled),
              self.assertRaises(asyncio.CancelledError)):
            await processor.process(state, item_id)
        self.assertEqual((await self.row(item_id))["state"], "classified")
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET updated_at = now() - interval '31 minutes'
                WHERE id = :id
            """), {"id": item_id})
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "marked_read"))
        self.assertEqual(primary.calls, 1)
        self.assertEqual(len(mailbox.stores), 1)


class OversizedTests(ProcessorFixture):
    async def test_a_message_over_the_cap_is_classified_not_skipped_as_gone(self):
        from test_mailtriage_imap import LARGE, LargeMailbox

        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id)
        mailbox = LargeMailbox({UID: LARGE}, size=30 * 1024 * 1024,
                               uidvalidity=UIDVALIDITY, uidnext=UID + 1)
        primary = Model([IMPORTANT])
        state = await self.state(primary)
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        row = await self.row(item_id)
        self.assertNotEqual(row["state"], "skipped")
        self.assertEqual((row["state"], row["important"]), ("done", True))
        self.assertIn("sign the attached contract", row["body_excerpt"])
        self.assertEqual(primary.calls, 1)
        extracted = await self.events(profile.id, "extracted")
        self.assertTrue(extracted[0]["detail"]["clipped"])
        self.assertNotIn(mail.FETCH_MESSAGE, [item for _, item in mailbox.fetched])


class SettleTests(ProcessorFixture):
    async def alerted(self, **overrides):
        profile = await self.profile(dry_run=False, **overrides)
        item_id = await self.item(profile.id)
        mailbox = mailbox_of()
        state = await self.state(Model([IMPORTANT]))
        with fake_imap(mailbox):
            await processor.process(state, item_id)
        job = (await self.jobs())[0]
        return profile, item_id, mailbox, state, job

    async def test_an_uncertain_delivery_is_notified_but_never_marks_read(self):
        profile, item_id, mailbox, state, job = await self.alerted()
        await self.deliver(job["id"], "uncertain")
        with fake_imap(mailbox):
            await processor.refresh_alerts(state)
        self.assertEqual((await self.row(item_id))["action"], "notified")
        self.assertEqual(writes(mailbox), [])
        self.assertIn(UID, mailbox.unseen)
        notified = await self.events(profile.id, "notified")
        self.assertEqual((notified[0]["detail"]["read"], notified[0]["detail"]["confirmed"]),
                         (False, False))

    async def test_a_failed_notify_with_retries_left_does_not_settle(self):
        profile, item_id, mailbox, state, job = await self.alerted()
        await self.deliver(job["id"], "failed", attempts=1)
        with fake_imap(mailbox):
            await processor.refresh_alerts(state)
        self.assertEqual((await self.row(item_id))["action"], "none")
        self.assertEqual(await self.events(profile.id, "notify_failed"), [])
        # notify retried and a channel took it: the item settles as delivered.
        await self.deliver(job["id"], "sent", attempts=2)
        with fake_imap(mailbox):
            await processor.refresh_alerts(state)
        self.assertEqual((await self.row(item_id))["action"], "notified")
        self.assertEqual(len(mailbox.stores), 1)

    async def test_a_profile_switched_to_dry_run_or_paused_is_not_marked_read(self):
        for column in ("dry_run", "enabled"):
            with self.subTest(column=column):
                await self.remove_fixture()
                await self.asyncSetUp()
                profile, item_id, mailbox, state, job = await self.alerted()
                async with self.engine.begin() as connection:
                    await connection.execute(text(
                        f"UPDATE mail_triage_profiles SET {column} = NOT {column} WHERE id = :id"),
                        {"id": profile.id})
                await self.deliver(job["id"], "sent")
                with fake_imap(mailbox):
                    await processor.refresh_alerts(state)
                self.assertEqual((await self.row(item_id))["action"], "notified")
                self.assertEqual(writes(mailbox), [])
                self.assertIn(UID, mailbox.unseen)

    async def test_a_transient_mark_read_failure_is_retried(self):
        profile, item_id, mailbox, state, job = await self.alerted()
        await self.deliver(job["id"], "sent")
        mailbox.refuse = "store"
        with fake_imap(mailbox):
            await processor.refresh_alerts(state)
        row = await self.row(item_id)
        self.assertEqual(row["action"], "none")
        self.assertEqual(row["notify_detail"]["read_attempts"], 1)
        retry = await self.events(profile.id, "retry_scheduled")
        self.assertEqual(retry[-1]["detail"]["phase"], "act")
        # Not due yet: nothing is tried (the refused attempt is the one STORE so far).
        mailbox.refuse = None
        tried = len(mailbox.stores)
        with fake_imap(mailbox):
            await processor.refresh_alerts(state)
        self.assertEqual((await self.row(item_id))["action"], "none")
        self.assertEqual(len(mailbox.stores), tried)
        await self.make_read_due(item_id)
        with fake_imap(mailbox):
            await processor.refresh_alerts(state)
        self.assertEqual((await self.row(item_id))["action"], "notified")
        self.assertEqual(len(mailbox.stores), tried + 1)
        self.assertNotIn(UID, mailbox.unseen)
        self.assertTrue((await self.events(profile.id, "notified"))[0]["detail"]["read"])

    async def test_mark_read_retries_stop_at_max_attempts(self):
        profile, item_id, mailbox, state, job = await self.alerted(max_attempts=2)
        await self.deliver(job["id"], "sent")
        mailbox.refuse = "store"
        with fake_imap(mailbox):
            await processor.refresh_alerts(state)
            self.assertEqual((await self.row(item_id))["action"], "none")
            await self.make_read_due(item_id)
            await processor.refresh_alerts(state)
        self.assertEqual((await self.row(item_id))["action"], "notified")
        self.assertFalse((await self.events(profile.id, "notified"))[0]["detail"]["read"])
        self.assertIn(UID, mailbox.unseen)

    async def test_an_item_whose_alert_job_was_purged_is_settled(self):
        profile, item_id, mailbox, state, job = await self.alerted()
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": job["id"]})
        self.assertIsNone((await self.row(item_id))["job_id"])
        with fake_imap(mailbox):
            await processor.refresh_alerts(state)
        self.assertEqual((await self.row(item_id))["action"], "notified_failed")
        self.assertEqual(len(await self.events(profile.id, "notify_failed")), 1)
        self.assertEqual(writes(mailbox), [])

    async def make_read_due(self, item_id: int):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET notify_detail = jsonb_set(notify_detail,
                    '{read_retry_at}', to_jsonb(CAST(now() - interval '1 second' AS text)))
                WHERE id = :id
            """), {"id": item_id})


class HelpersTests(unittest.TestCase):
    def test_mark_important_read_defaults_to_true(self):
        profile = Profile(id=1, person_key="owner", name="Mail")
        self.assertTrue(processor.mark_important_read(profile))
        self.assertTrue(processor.mark_important_read(
            profile.model_copy(update={"mark_important_read": True})))
        self.assertFalse(processor.mark_important_read(
            profile.model_copy(update={"mark_important_read": False})))

    def test_safe_error_keeps_mail_words_and_hides_the_rest(self):
        from biflok import mail

        self.assertEqual(processor.safe_error(LookupError(mail.FLAG_FAILED)), mail.FLAG_FAILED)
        self.assertNotIn("select", processor.safe_error(RuntimeError("SELECT refused")))

    def test_the_classifier_contract_is_the_one_used(self):
        self.assertTrue(callable(classifier.classify))
        self.assertEqual(notifier.alert_key(1, 2, 3, "alert"), notifier.alert_key(1, 2, 3, "alert"))
        self.assertNotEqual(notifier.alert_key(1, 2, 3, "alert"),
                            notifier.alert_key(1, 2, 3, "failure"))
