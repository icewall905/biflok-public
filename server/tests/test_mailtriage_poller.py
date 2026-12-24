"""The mail-triage poll against the fake IMAP server and the disposable database (MT-13).

03 §3.1 in one branch per test: a first run that keeps no backlog, a backfill, a UIDVALIDITY
change that rebases the cursor, new UNSEEN mail inserted with its headers, the 200-a-poll cap,
a first-run backfill that dies between its inserts and its cursor write, the 1/2/5/10/15-minute
backoff and the single outage alert after 30 minutes. Every test reads
a real ``mail_triage_profiles`` row, because the poll writes its cursor and poll state there;
the mailbox is ``test_mail.py``'s :class:`FakeMailbox`, which records every command, so a test
can prove the poll never sent a ``STORE`` or any other write. No test opens a real connection.
"""

from __future__ import annotations

import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_mail import ACCOUNT, FakeMailbox, collected_logs, fake_imap

from biflok import mail
from biflok.db import database_url
from biflok.mailtriage import poller, store
from biflok.mailtriage.models import ProfileCreate

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)

WRITE_VERBS = {"STORE", "EXPUNGE", "MOVE", "COPY", "DELETE", "APPEND", "CREATE", "RENAME", "SUBSCRIBE"}
UIDVALIDITY = 500_100


def writes(mailbox: FakeMailbox) -> list[tuple]:
    """Every command the fake server saw that could change the mailbox."""
    return [call for call in mailbox.calls if call[0] == "uid" and str(call[1]).upper() in WRITE_VERBS]


def messages(count: int, unseen: set[int] | None = None) -> tuple[dict[int, str], set[int]]:
    """``count`` messages with UIDs 1..count, all unseen unless named."""
    bodies = {
        uid: (
            f"Date: Mon, 15 Dec 2026 09:0{uid % 10}:00 +0100\r\n"
            f"From: Sender {uid} <sender{uid}@example.dk>\r\n"
            f"To: me@example.dk\r\n"
            f"Subject: Message {uid}\r\n"
            f"Message-ID: <fixture-{uid}@example.dk>\r\n"
            "\r\nBody\r\n"
        )
        for uid in range(1, count + 1)
    }
    return bodies, set(range(1, count + 1)) if unseen is None else unseen


def client() -> mail.MailClient:
    return mail.MailClient(ACCOUNT)


def body_for(uid: int) -> str:
    """One fixture message source for an arbitrary UID, in ``messages``' format."""
    return (
        f"Date: Mon, 15 Dec 2026 09:0{uid % 10}:00 +0100\r\n"
        f"From: Sender {uid} <sender{uid}@example.dk>\r\n"
        f"To: me@example.dk\r\n"
        f"Subject: Message {uid}\r\n"
        f"Message-ID: <fixture-{uid}@example.dk>\r\n"
        "\r\nBody\r\n"
    )


class ArrivingMailbox(FakeMailbox):
    """A fake mailbox that delivers one new unseen message before a chosen SEARCH answer.

    The arrival takes the next UID, so it sits at or above the UIDNEXT the poll read when
    it started — where a real server puts mail that arrives while a poll is in flight.
    ``before_search`` counts SEARCH commands from the first poll on.
    """

    def __init__(self, *args, before_search: int, uid: int, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.before_search = before_search
        self.arrival_uid = uid
        self.arrived = False
        self.search_count = 0

    def search_answer(self, *criteria: str) -> bytes:
        self.search_count += 1
        if not self.arrived and self.search_count >= self.before_search:
            self.arrived = True
            self.messages[self.arrival_uid] = body_for(self.arrival_uid)
            self.unseen.add(self.arrival_uid)
            self.answered.append(self.arrival_uid)
            self.uidnext = max(self.uidnext, self.arrival_uid + 1)
        return super().search_answer(*criteria)


class BusyMailbox(FakeMailbox):
    """A fake mailbox that delivers one new unseen message before every SEARCH answer."""

    def __init__(self, *args, first_uid: int, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.next_uid = first_uid

    def search_answer(self, *criteria: str) -> bytes:
        uid = self.next_uid
        self.next_uid += 1
        self.messages[uid] = body_for(uid)
        self.unseen.add(uid)
        self.answered.append(uid)
        self.uidnext = max(self.uidnext, uid + 1)
        return super().search_answer(*criteria)


@requires_database
class PollerFixture(unittest.IsolatedAsyncioTestCase):
    """One person and one profile per test, swept up afterwards."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"mailtriage-poller-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE :prefix"), {"prefix": "mailtriage-poller-%"})
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:key, 'Poller Fixture', 'adult', 'Europe/Copenhagen')"), {"key": self.person})
            self.account_id = await connection.scalar(text("""
                INSERT INTO person_accounts (person_key, kind, label, config)
                VALUES (:person, 'imap', 'Fixture', '{"host": "imap.example", "username": "me@example"}')
                RETURNING id
            """), {"person": self.person})
        self.addAsyncCleanup(self.remove_fixture)

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM mail_triage_profiles WHERE person_key = :person"), {"person": self.person})
            await connection.execute(
                text("DELETE FROM person_accounts WHERE person_key = :person"), {"person": self.person})
            await connection.execute(text("DELETE FROM people WHERE key = :person"), {"person": self.person})
            await connection.execute(text("DELETE FROM jobs WHERE owner = :person"), {"person": self.person})

    async def profile(self, **overrides):
        data = ProfileCreate(account_id=self.account_id, name="Personal mail", **overrides)
        return await store.create_profile(self.engine, self.person, data, created_by="tester")

    async def reload(self, profile_id: int):
        return await store.get_profile(self.engine, profile_id)

    async def items(self, profile_id: int) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT * FROM mail_triage_items WHERE profile_id = :profile ORDER BY uid
            """), {"profile": profile_id})
            return [dict(row) for row in rows.mappings()]

    async def events(self, profile_id: int, kind: str | None = None) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT item_id, kind, detail FROM mail_triage_events
                WHERE profile_id = :profile AND (CAST(:kind AS text) IS NULL OR kind = :kind)
                ORDER BY id
            """), {"profile": profile_id, "kind": kind})
            return [dict(row) for row in rows.mappings()]

    async def jobs(self) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT id, kind, message, notify_status, idempotency_key
                FROM jobs WHERE owner = :owner ORDER BY id
            """), {"owner": self.person})
            return [dict(row) for row in rows.mappings()]

    async def set_row(self, profile_id: int, **values):
        async with self.engine.begin() as connection:
            assignments = ", ".join(f"{key} = :{key}" for key in values)
            await connection.execute(
                text(f"UPDATE mail_triage_profiles SET {assignments} WHERE id = :id"),
                {**values, "id": profile_id})

    def assert_no_write(self, mailbox: FakeMailbox):
        self.assertEqual(writes(mailbox), [])
        self.assertTrue(all(call[2] is True for call in mailbox.calls if call[0] == "select"),
                        [call for call in mailbox.calls if call[0] == "select"])


class FirstRunTests(PollerFixture):
    async def test_a_first_run_sets_the_cursor_after_the_newest_message_and_keeps_no_backlog(self):
        profile = await self.profile()
        bodies, unseen = messages(3)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=4)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(found, [])
        self.assertEqual(await self.items(profile.id), [])
        stored = await self.reload(profile.id)
        self.assertEqual((stored.cursor.uidvalidity, stored.cursor.last_seen_uid), (UIDVALIDITY, 3))
        self.assertIsNotNone(stored.last_poll_at)
        self.assertIsNone(stored.last_error)
        self.assertEqual(mailbox.searches, [])
        self.assert_no_write(mailbox)

    async def test_a_first_run_with_a_backfill_enqueues_the_recent_unread_mail(self):
        profile = await self.profile(backfill_unread_days=3)
        bodies, unseen = messages(3)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=4)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(len(found), 3)
        items = await self.items(profile.id)
        self.assertEqual([row["uid"] for row in items], [1, 2, 3])
        self.assertEqual(set(found), {row["id"] for row in items})
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 3)
        self.assertEqual(len(await self.events(profile.id, "queued")), 3)
        since = (datetime.now(UTC) - timedelta(days=3)).date()
        # One count and one page search, both with the same criteria, and no write.
        self.assertEqual(mailbox.searches, [("SINCE", mail.imap_date(since), "UNSEEN")] * 2)
        self.assert_no_write(mailbox)

    async def test_no_backfill_along_the_way_asks_for_no_date(self):
        self.assertIsNone(poller.backfill_since(0))
        self.assertEqual(poller.backfill_since(2), (datetime.now(UTC) - timedelta(days=2)).date())


class UidvalidityTests(PollerFixture):
    async def test_a_changed_uidvalidity_records_an_event_rebases_and_enqueues_nothing(self):
        profile = await self.profile()
        await self.set_row(profile.id, uidvalidity=UIDVALIDITY - 1, last_seen_uid=6)
        profile = await self.reload(profile.id)
        bodies, unseen = messages(5)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=6)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(found, [])
        self.assertEqual(await self.items(profile.id), [])
        stored = await self.reload(profile.id)
        self.assertEqual((stored.cursor.uidvalidity, stored.cursor.last_seen_uid), (UIDVALIDITY, 5))
        self.assertIsNone(stored.last_error)
        changed = await self.events(profile.id, "uidvalidity_changed")
        self.assertEqual(len(changed), 1)
        self.assertEqual((changed[0]["detail"]["old"], changed[0]["detail"]["new"]),
                         (UIDVALIDITY - 1, UIDVALIDITY))
        self.assertEqual(mailbox.searches, [])
        self.assert_no_write(mailbox)


class NewMailTests(PollerFixture):
    async def test_new_unseen_uid_is_inserted_with_its_headers_and_one_queued_event(self):
        profile = await self.profile()
        await self.set_row(profile.id, uidvalidity=UIDVALIDITY, last_seen_uid=2)
        profile = await self.reload(profile.id)
        bodies, unseen = messages(3, unseen={1, 3, 9})
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=4)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        rows = await self.items(profile.id)
        # The fake answers the ``3:*`` range with every UID it holds from 3 on, whatever their
        # flags; the client keeps the ids above the cursor and its one SEARCH answer, so 9
        # (past UIDNEXT, not held) is dropped by the FETCH and only 3 becomes an item.
        self.assertEqual(len(found), 1, mailbox.searches)
        self.assertEqual([row["uid"] for row in rows], [3])
        row = rows[0]
        self.assertEqual(row["id"], found[0])
        self.assertEqual(row["state"], "new")
        self.assertEqual(row["subject"], "Message 3")
        self.assertEqual(row["from_addr"], "sender3@example.dk")
        self.assertEqual(row["from_name"], "Sender 3")
        self.assertEqual(row["to_addr"], "me@example.dk")
        self.assertEqual(row["message_id"], "<fixture-3@example.dk>")
        # The Date header is 09:03 +0100, stored as the same instant in UTC.
        self.assertEqual(row["sent_at"], datetime(2026, 12, 15, 8, 3, tzinfo=UTC))
        self.assertFalse(row["has_attachments"])
        self.assertIsNone(row["body_excerpt"])
        self.assertEqual(len(mailbox.fetched), 1)
        self.assertEqual(mailbox.fetched[0][0], 3)
        stored = await self.reload(profile.id)
        self.assertEqual(stored.cursor.last_seen_uid, 3)
        self.assertGreater(stored.next_poll_at, datetime.now(UTC) + timedelta(seconds=25))
        queued = await self.events(profile.id, "queued")
        self.assertEqual([event["item_id"] for event in queued], found)
        self.assert_no_write(mailbox)

    async def test_a_second_poll_with_no_new_mail_inserts_nothing_and_sends_no_store(self):
        profile = await self.profile()
        await self.set_row(profile.id, uidvalidity=UIDVALIDITY, last_seen_uid=4)
        profile = await self.reload(profile.id)
        bodies, unseen = messages(4)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=5)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(found, [])
        self.assertEqual(await self.items(profile.id), [])
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 4)
        # A real server answers an empty range with its last UID; the client filters it out.
        self.assertEqual(mailbox.searches, [("UID", "5:*", "UNSEEN")])
        self.assertEqual(mailbox.fetched, [])
        self.assert_no_write(mailbox)

    async def test_more_than_two_hundred_new_messages_are_capped_and_the_rest_wait(self):
        profile = await self.profile()
        await self.set_row(profile.id, uidvalidity=UIDVALIDITY, last_seen_uid=0)
        profile = await self.reload(profile.id)
        bodies, unseen = messages(250)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=251)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        # The oldest 200 are taken, never the newest, so a page cannot skip the mail below it.
        self.assertEqual(len(found), 200)
        uids = [row["uid"] for row in await self.items(profile.id)]
        self.assertEqual((len(uids), min(uids), max(uids)), (200, 1, 200))
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 200)
        self.assert_no_write(mailbox)
        # The next poll takes the remaining 50 and no more.
        with fake_imap(mailbox):
            rest = await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(len(rest), 50)
        uids = [row["uid"] for row in await self.items(profile.id)]
        self.assertEqual((len(uids), min(uids), max(uids)), (250, 1, 250))
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 250)
        self.assert_no_write(mailbox)


class BackoffTests(PollerFixture):
    async def test_each_failure_backs_off_one_two_five_ten_then_fifteen_minutes(self):
        profile = await self.profile()
        mailbox = FakeMailbox(refuse="select")
        expected = (1, 2, 5, 10, 15, 15)
        # ``error_since`` keeps the first failure of the outage: the step is its age.
        starts = (0.5, 2, 4, 9, 20, 40)
        with fake_imap(mailbox):
            for minutes, wait in zip(starts, expected, strict=True):
                await self.set_row(profile.id, error_since=datetime.now(UTC) - timedelta(minutes=minutes))
                profile = await self.reload(profile.id)
                found = await poller.poll(self.engine, client(), profile)
                self.assertEqual(found, [])
                stored = await self.reload(profile.id)
                self.assertTrue(stored.last_error)
                self.assertNotIn(ACCOUNT.secret, stored.last_error)
                delay = stored.next_poll_at - datetime.now(UTC)
                self.assertGreaterEqual(delay, timedelta(minutes=wait) - timedelta(seconds=1))
                self.assertLess(delay, timedelta(minutes=wait, seconds=20))
        self.assertEqual(len(await self.events(profile.id, "poll_failed")), len(starts))
        self.assert_no_write(mailbox)
        self.assertEqual(poller.backoff(1), timedelta(minutes=1))
        self.assertEqual(poller.backoff(4), timedelta(minutes=10))
        self.assertEqual(poller.backoff(99), timedelta(minutes=15))

    async def test_an_imap_error_stores_user_safe_words_and_no_secret(self):
        profile = await self.profile()
        mailbox = FakeMailbox(refuse="login")
        with fake_imap(mailbox):
            await poller.poll(self.engine, client(), profile)
        stored = await self.reload(profile.id)
        self.assertEqual(stored.last_error, mail.REJECTED)
        self.assertIsNotNone(stored.error_since)
        self.assertLessEqual(stored.error_since, datetime.now(UTC))

    async def test_a_recovered_poll_clears_the_error_and_the_outage(self):
        profile = await self.profile()
        await self.set_row(profile.id, last_error=mail.UNREACHABLE,
                           error_since=datetime.now(UTC) - timedelta(minutes=20), outage_alerted=True)
        profile = await self.reload(profile.id)
        bodies, unseen = messages(1, unseen=set())
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=2)
        with fake_imap(mailbox):
            await poller.poll(self.engine, client(), profile)
        stored = await self.reload(profile.id)
        self.assertIsNone(stored.last_error)
        self.assertIsNone(stored.error_since)
        self.assertFalse(stored.outage_alerted)
        self.assertEqual((stored.cursor.uidvalidity, stored.cursor.last_seen_uid), (UIDVALIDITY, 1))

    async def test_logs_carry_no_subject(self):
        profile = await self.profile()
        await self.set_row(profile.id, uidvalidity=UIDVALIDITY, last_seen_uid=0)
        profile = await self.reload(profile.id)
        bodies, unseen = messages(2)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=3)
        with collected_logs() as records, fake_imap(mailbox):
            await poller.poll(self.engine, client(), profile)
        logged = json.dumps([record.getMessage() for record in records])
        self.assertNotIn("Message 1", logged)
        self.assertNotIn(ACCOUNT.secret, logged)


class OutageAlertTests(PollerFixture):
    async def test_an_outage_alerts_once_after_thirty_minutes(self):
        profile = await self.profile()
        await self.set_row(profile.id, error_since=datetime.now(UTC) - timedelta(minutes=31))
        profile = await self.reload(profile.id)
        mailbox = FakeMailbox(refuse="select")
        with fake_imap(mailbox):
            await poller.poll(self.engine, client(), profile)
            await poller.poll(self.engine, client(), await self.reload(profile.id))
            await poller.poll(self.engine, client(), await self.reload(profile.id))
        jobs = await self.jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["kind"], "mail_alert")
        self.assertIn("can't reach your mailbox", jobs[0]["message"])
        self.assertTrue((await self.reload(profile.id)).outage_alerted)
        self.assertEqual(len(await self.events(profile.id, "outage_alerted")), 1)
        self.assertEqual(len(await self.events(profile.id, "poll_failed")), 3)

    async def test_a_short_outage_queues_no_alert(self):
        profile = await self.profile()
        mailbox = FakeMailbox(refuse="select")
        with fake_imap(mailbox):
            await poller.poll(self.engine, client(), profile)
        self.assertEqual(await self.jobs(), [])
        self.assertFalse((await self.reload(profile.id)).outage_alerted)

    async def test_a_recovered_mailbox_can_alert_again_at_the_next_outage(self):
        profile = await self.profile()
        await self.set_row(profile.id, error_since=datetime.now(UTC) - timedelta(minutes=31))
        with fake_imap(FakeMailbox(refuse="select")):
            await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(len(await self.jobs()), 1)
        bodies, unseen = messages(1, unseen=set())
        with fake_imap(FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=2)):
            await poller.poll(self.engine, client(), await self.reload(profile.id))
        recovered = await self.reload(profile.id)
        self.assertFalse(recovered.outage_alerted)
        self.assertIsNone(recovered.error_since)
        # A later outage starts afresh and can alert once of its own.
        await self.set_row(profile.id, error_since=datetime.now(UTC) - timedelta(minutes=31))
        with fake_imap(FakeMailbox(refuse="select")):
            await poller.poll(self.engine, client(), await self.reload(profile.id))
            await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertTrue((await self.reload(profile.id)).outage_alerted)
        self.assertEqual(len(await self.events(profile.id, "outage_alerted")), 2)
        # One job per outage: the second outage's key differs from the first's.
        jobs = await self.jobs()
        self.assertEqual(len(jobs), 2)
        self.assertNotEqual(jobs[0]["idempotency_key"], jobs[1]["idempotency_key"])


class HeaderSafetyTests(PollerFixture):
    async def test_a_malformed_date_header_stores_no_sent_at_and_does_not_wedge_the_poll(self):
        profile = await self.profile()
        await self.set_row(profile.id, uidvalidity=UIDVALIDITY, last_seen_uid=0)
        profile = await self.reload(profile.id)
        bodies = {1: "From: A <a@example.dk>\r\nTo: me@example.dk\r\nSubject: Bad date\r\n"
                     "Date: not-a-date-at-all\r\nMessage-ID: <bad@example.dk>\r\n\r\nHej\r\n"}
        mailbox = FakeMailbox(bodies, unseen={1}, uidvalidity=UIDVALIDITY, uidnext=2)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(len(found), 1)
        rows = await self.items(profile.id)
        self.assertIsNone(rows[0]["sent_at"])
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 1)
        self.assertIsNone((await self.reload(profile.id)).last_error)

    async def test_a_pre_existing_item_is_not_duplicated_and_gets_no_second_queued_event(self):
        profile = await self.profile()
        await self.set_row(profile.id, uidvalidity=UIDVALIDITY, last_seen_uid=0)
        profile = await self.reload(profile.id)
        existing = await store.insert_new(self.engine, profile.id, UIDVALIDITY, 1,
                                          {"subject": "Already here", "from": "A <a@example.dk>"})
        self.assertIsNotNone(existing)
        bodies, unseen = messages(2)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=3)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        uids = [row["uid"] for row in await self.items(profile.id)]
        self.assertEqual(uids, [1, 2])
        self.assertNotIn(existing, found)
        self.assertEqual(len(found), 1)
        queued = await self.events(profile.id, "queued")
        self.assertEqual([event["item_id"] for event in queued if event["item_id"] == existing], [])
        self.assertEqual(len([event for event in queued if event["item_id"] != existing]), 1)
        self.assert_no_write(mailbox)


class BackfillPagingTests(PollerFixture):
    async def test_a_backfill_larger_than_the_search_page_is_not_lost(self):
        # The client's search page defaults to 20 (capped at 50); a 30-message backfill must
        # still arrive whole, so the poller pages the search rather than trusting one answer.
        profile = await self.profile(backfill_unread_days=3)
        bodies, unseen = messages(30)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=31)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(len(found), 30)
        uids = [row["uid"] for row in await self.items(profile.id)]
        self.assertEqual(uids, list(range(1, 31)))
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 30)
        self.assert_no_write(mailbox)

    async def test_a_backfill_across_the_search_page_limit_is_not_lost(self):
        # The client clamps every page to 50 (MAX_LIMIT); 120 recent unread must still arrive.
        profile = await self.profile(backfill_unread_days=3)
        bodies, unseen = messages(120)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=121)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(len(found), 120)
        self.assertEqual([row["uid"] for row in await self.items(profile.id)], list(range(1, 121)))
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 120)
        self.assert_no_write(mailbox)

    async def test_a_backfill_is_capped_at_two_hundred_and_the_rest_wait(self):
        profile = await self.profile(backfill_unread_days=3)
        bodies, unseen = messages(230)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=231)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        # The oldest 200 are kept, and the cursor sits at the newest one inserted, so the
        # remaining 30 come on the next poll and nothing is skipped.
        self.assertEqual(len(found), 200)
        uids = [row["uid"] for row in await self.items(profile.id)]
        self.assertEqual(uids, list(range(1, 201)))
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 200)
        self.assert_no_write(mailbox)
        with fake_imap(mailbox):
            rest = await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(len(rest), 30)
        uids = [row["uid"] for row in await self.items(profile.id)]
        self.assertEqual(uids, list(range(1, 231)))
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 230)
        self.assert_no_write(mailbox)

    async def test_a_failure_before_the_cursor_is_written_keeps_the_backfill_for_next_time(self):
        profile = await self.profile(backfill_unread_days=3)
        bodies, unseen = messages(3)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=4,
                              refuse="fetch")
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(found, [])
        self.assertEqual(await self.items(profile.id), [])
        failed = await self.reload(profile.id)
        self.assertIsNone(failed.cursor.uidvalidity)
        self.assertIsNone(failed.cursor.last_seen_uid)
        self.assertEqual(failed.last_error, mail.SEARCH_FAILED)
        # With the mailbox back, the whole backfill is enqueued as on a first run.
        healthy = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=4)
        with fake_imap(healthy):
            found = await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(len(found), 3)
        self.assertEqual([row["uid"] for row in await self.items(profile.id)], [1, 2, 3])
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 3)


class BackfillArrivalTests(PollerFixture):
    """Mail arriving during a first-run backfill must never strand a message below the cursor.

    Each test injects new unseen mail mid-backfill and asserts that every message that
    matched — the pre-existing ones and the arrivals — ends up with an item row, that the
    cursor stops below nothing it skipped, and that the poll never writes to the mailbox.
    """

    async def test_an_arrival_between_the_count_and_the_page_loses_nothing(self):
        # The reviewer's reproduction: five unseen messages, and UID 6 delivered between
        # the backfill's count SEARCH and its page SEARCH.
        profile = await self.profile(backfill_unread_days=3)
        bodies, unseen = messages(5)
        mailbox = ArrivingMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=6,
                                  before_search=2, uid=6)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(len(found), 5)
        self.assertEqual([row["uid"] for row in await self.items(profile.id)], [1, 2, 3, 4, 5])
        # The arrival sits above the UIDNEXT the poll snapshotted, so it is not read now;
        # the cursor stops below it and the next poll collects it.
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 5)
        self.assert_no_write(mailbox)
        with fake_imap(mailbox):
            rest = await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(len(rest), 1)
        rows = await self.items(profile.id)
        self.assertEqual([row["uid"] for row in rows], [1, 2, 3, 4, 5, 6])
        cursor = (await self.reload(profile.id)).cursor.last_seen_uid
        self.assertEqual(cursor, 6)
        # Nothing that matched is left below the cursor without an item row.
        self.assertEqual([row["uid"] for row in rows if row["uid"] <= cursor],
                         [1, 2, 3, 4, 5, 6])
        self.assert_no_write(mailbox)

    async def test_an_arrival_at_a_page_boundary_of_a_paged_backfill_loses_nothing(self):
        # 120 matches page three times over; the arrival (UID 121) lands between the first
        # page and the second — before the third SEARCH, which opens the second page.
        profile = await self.profile(backfill_unread_days=3)
        bodies, unseen = messages(120)
        mailbox = ArrivingMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=121,
                                  before_search=3, uid=121)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(len(found), 120)
        self.assertEqual([row["uid"] for row in await self.items(profile.id)],
                         list(range(1, 121)))
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 120)
        self.assert_no_write(mailbox)
        with fake_imap(mailbox):
            rest = await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(len(rest), 1)
        self.assertEqual([row["uid"] for row in await self.items(profile.id)],
                         list(range(1, 122)))
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 121)
        self.assert_no_write(mailbox)

    async def test_an_arrival_between_a_pages_count_and_its_page_is_rewindowed(self):
        # The arrival lands between the second page's count SEARCH and its page SEARCH, so
        # the window first asked for no longer reaches the bottom of the answer: the poller
        # must take a fresh window (one extra SEARCH) instead of reading a shifted slice.
        profile = await self.profile(backfill_unread_days=3)
        bodies, unseen = messages(120)
        mailbox = ArrivingMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=121,
                                  before_search=4, uid=121)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(len(found), 120)
        self.assertEqual([row["uid"] for row in await self.items(profile.id)],
                         list(range(1, 121)))
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 120)
        self.assertEqual(len(mailbox.searches), 7)
        self.assert_no_write(mailbox)
        with fake_imap(mailbox):
            rest = await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(len(rest), 1)
        self.assertEqual([row["uid"] for row in await self.items(profile.id)],
                         list(range(1, 122)))
        self.assert_no_write(mailbox)

    async def test_a_backfill_that_never_settles_fails_without_moving_the_cursor(self):
        # Mail arrives before every SEARCH, so no page window can ever be verified. The
        # poll must give up without writing a cursor: every message stays unread and
        # unhandled rather than being stranded below a cursor that skipped it.
        profile = await self.profile(backfill_unread_days=3)
        bodies, unseen = messages(120)
        mailbox = BusyMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=121,
                              first_uid=121)
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), profile)
        self.assertEqual(found, [])
        self.assertEqual(await self.items(profile.id), [])
        failed = await self.reload(profile.id)
        self.assertIsNone(failed.cursor.uidvalidity)
        self.assertIsNone(failed.cursor.last_seen_uid)
        self.assertEqual(failed.last_error, mail.MAILBOX_CHANGED)
        self.assert_no_write(mailbox)


class FirstRunCrashTests(PollerFixture):
    """A first-run backfill that dies between its inserts and its cursor write skips nothing.

    Each item row is committed on its own, so a crash, deploy or database error after the
    last insert and before the cursor write leaves the rows in place and the cursor null.
    The next poll is still a first run and re-collects the same oldest UIDs; every insert
    now conflicts, and the cursor must still stop at the newest collected UID rather than
    jump to UIDNEXT - 1, above the cap tail that never got an item row.
    """

    async def test_a_crash_between_the_inserts_and_the_cursor_write_skips_no_message(self):
        # The reviewer's reproduction: 300 pre-existing unseen messages (UIDNEXT 301) and a
        # backfill capped at 200. Poll A inserts the oldest 200 and then fails at the cursor
        # write; poll B re-collects the same 200 and every insert conflicts.
        profile = await self.profile(backfill_unread_days=3)
        bodies, unseen = messages(300)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=301)

        async def fail_cursor_write(*args, **kwargs):
            raise RuntimeError("simulated failure between the inserts and the cursor write")

        with fake_imap(mailbox), mock.patch.object(store, "set_cursor", fail_cursor_write):
            found = await poller.poll(self.engine, client(), profile)
        # Poll A: the 200 inserts committed, the cursor write failed, and the poll recorded
        # the failure — the rows exist but the cursor is still null.
        self.assertEqual(found, [])
        self.assertEqual([row["uid"] for row in await self.items(profile.id)],
                         list(range(1, 201)))
        failed = await self.reload(profile.id)
        self.assertIsNone(failed.cursor.uidvalidity)
        self.assertIsNone(failed.cursor.last_seen_uid)
        self.assertEqual(failed.last_error, poller.FALLBACK_ERROR)

        # Poll B: still a first run; the same oldest 200 are re-collected and all conflict,
        # so nothing new is inserted — but the cursor must not jump to UIDNEXT - 1 (300).
        with fake_imap(mailbox):
            found = await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(found, [])
        self.assertEqual(len(await self.items(profile.id)), 200)
        cursor = (await self.reload(profile.id)).cursor
        self.assertEqual(cursor.uidvalidity, UIDVALIDITY)
        # It stops at the newest collected UID, below the cap tail of 201..300.
        self.assertEqual(cursor.last_seen_uid, 200)

        # Poll C: steady state now, and the tail is collected — all 300 get item rows.
        with fake_imap(mailbox):
            rest = await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(len(rest), 100)
        rows = await self.items(profile.id)
        self.assertEqual([row["uid"] for row in rows], list(range(1, 301)))
        final = (await self.reload(profile.id)).cursor.last_seen_uid
        self.assertEqual(final, 300)
        # Nothing that matched is left below the final cursor without an item row.
        self.assertEqual([row["uid"] for row in rows if row["uid"] <= final],
                         list(range(1, 301)))
        self.assert_no_write(mailbox)


class SteadyStateCrashTests(PollerFixture):
    """A steady-state poll that dies between a full page of inserts and its cursor write.

    The rows are committed one by one, so the next poll collects the same oldest 200 UIDs and
    every insert conflicts. The cursor must still advance to the newest collected UID with a
    row, or every later poll would collect the same page forever and the tail never arrives.
    """

    async def test_a_crash_before_the_cursor_write_does_not_stall_the_cursor(self):
        profile = await self.profile()
        await self.set_row(profile.id, uidvalidity=UIDVALIDITY, last_seen_uid=0)
        bodies, unseen = messages(250)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=251)

        async def fail_cursor_write(*args, **kwargs):
            raise RuntimeError("simulated failure between the inserts and the cursor write")

        with fake_imap(mailbox), mock.patch.object(store, "set_cursor", fail_cursor_write):
            await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(len(await self.items(profile.id)), 200)
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 0)

        # Every insert of the re-collected page conflicts; the cursor still moves to 200.
        with fake_imap(mailbox):
            again = await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(again, [])
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 200)

        with fake_imap(mailbox):
            rest = await poller.poll(self.engine, client(), await self.reload(profile.id))
        self.assertEqual(len(rest), 50)
        self.assertEqual([row["uid"] for row in await self.items(profile.id)],
                         list(range(1, 251)))
        self.assertEqual((await self.reload(profile.id)).cursor.last_seen_uid, 250)
        self.assert_no_write(mailbox)


class LoggingTests(PollerFixture):
    async def test_no_log_carries_a_subject_or_a_body_in_the_message_or_its_extra(self):
        profile = await self.profile()
        await self.set_row(profile.id, uidvalidity=UIDVALIDITY, last_seen_uid=0)
        profile = await self.reload(profile.id)
        bodies, unseen = messages(2)
        mailbox = FakeMailbox(bodies, unseen=unseen, uidvalidity=UIDVALIDITY, uidnext=3)
        with collected_logs() as records, fake_imap(mailbox):
            await poller.poll(self.engine, client(), profile)
        rendered = json.dumps([(record.getMessage(), record.__dict__, record.args)
                               for record in records], default=str)
        for secret in ("Message 1", "Message 2", "Body", "sender1@", ACCOUNT.secret):
            self.assertNotIn(secret, rendered)
        self.assertTrue(records, "the poll should log its outcome")


class SafeErrorTests(unittest.TestCase):
    def test_only_mail_pys_own_user_safe_words_are_repeated(self):
        self.assertEqual(poller.safe_error(LookupError(mail.UNREACHABLE)), mail.UNREACHABLE)
        self.assertEqual(poller.safe_error(KeyError("uid")), poller.FALLBACK_ERROR)
        self.assertEqual(poller.safe_error(IndexError("list index")), poller.FALLBACK_ERROR)
        self.assertEqual(poller.safe_error(LookupError("a password")), poller.FALLBACK_ERROR)
        self.assertEqual(poller.safe_error(RuntimeError("boom")), poller.FALLBACK_ERROR)
        # A crafted LookupError that only looks like a mail.py message is not echoed.
        crafted = LookupError("The mail server could not open the folder <script>@room secret")
        self.assertEqual(poller.safe_error(crafted), poller.FALLBACK_ERROR)
