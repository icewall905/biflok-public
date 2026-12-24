"""The IMAP additions mail triage stands on, against the fake server of ``test_mail``.

MT-04 of the mail-bee plan. No test here opens a real connection: the fake mailbox in
``test_mail.py`` answers from fixture messages and records every command, so a test can see
exactly which UIDs were searched and which flags were stored. The one write this module may
make is ``UID STORE <uid> ±FLAGS.SILENT (\\Seen)`` on one message after the folder's
UIDVALIDITY has been re-checked; every other read must stay read-only, and a test asserts the
fake server saw no other write command at all. The account lookup reads the disposable
database, because a named account's password is a real sealed ``person_accounts`` row.
"""

from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_mail import ACCOUNT, HOST, PASSWORD, USER, FakeMailbox, fake_imap

from biflok import mail
from biflok.db import database_url
from biflok.settings_store import SecretBox

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
WRITE_VERBS = {"STORE", "EXPUNGE", "MOVE", "COPY", "DELETE", "APPEND", "CREATE", "RENAME", "SUBSCRIBE"}


def writes(mailbox: FakeMailbox) -> list[tuple]:
    """Every command the fake server saw that could change the mailbox."""
    return [call for call in mailbox.calls if call[0] == "uid" and call[1].upper() in WRITE_VERBS]


LARGE = (
    "From: Office <office@example.dk>\r\n"
    "To: me@example.dk\r\n"
    "Subject: Huge scan attached\r\n"
    "MIME-Version: 1.0\r\n"
    'Content-Type: multipart/mixed; boundary="b1"\r\n'
    "\r\n"
    "--b1\r\n"
    "Content-Type: text/plain; charset=utf-8\r\n"
    "\r\n"
    "Please sign the attached contract by Friday.\r\n"
    "--b1\r\n"
    "Content-Type: application/pdf\r\n"
    "Content-Transfer-Encoding: base64\r\n"
    "\r\n"
    + "QUJD" * 2000 + "\r\n--b1--\r\n"
)


class LargeMailbox(FakeMailbox):
    """A fake server that reports a message over the cap and answers the clipped reads."""

    def __init__(self, messages: dict[int, str], *, size: int, **options) -> None:
        super().__init__(messages, unseen=set(messages), **options)
        self.size = size

    def fetch_size(self, uid) -> list[bytes]:
        number = int(uid)
        if number not in self.messages:
            return [b""]
        return [f"1 (UID {number} RFC822.SIZE {self.size})".encode()]

    def fetch_headers(self, uids: str) -> list:
        item = self.calls[-1][3]
        if item not in (mail.FETCH_HEADER, mail.FETCH_TEXT_START):
            return super().fetch_headers(uids)
        number = int(uids)
        raw = (self.messages.get(number) or "").encode("utf-8")
        if not raw:
            return [b""]
        head, _, body = raw.partition(b"\r\n\r\n")
        if item == mail.FETCH_HEADER:
            part, name = head + b"\r\n\r\n", "BODY[HEADER]"
        else:
            part, name = body[:mail.CLIPPED_BODY], "BODY[TEXT]<0>"
        return [(f"1 (UID {number} {name} {{{len(part)}}}".encode(), part), b")"]


class StatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_reads_uidvalidity_and_uidnext_without_writing(self):
        mailbox = FakeMailbox({4: "", 7: "", 9: ""}, uidvalidity=42, uidnext=10)
        with fake_imap(mailbox):
            self.assertEqual(await mail.MailClient(ACCOUNT).status(), (42, 10))
        self.assertIn(("select", "INBOX", True), mailbox.calls)
        self.assertEqual(writes(mailbox), [])


class UnseenAfterTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_unseen_messages_newer_than_the_cursor_come_back_newest_first(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            self.assertEqual(await mail.MailClient(ACCOUNT).unseen_after(0), [9, 4])
            self.assertEqual(await mail.MailClient(ACCOUNT).unseen_after(5), [9])
        self.assertEqual(mailbox.searches, [("UID", "1:*", "UNSEEN"), ("UID", "6:*", "UNSEEN")])
        self.assertEqual(writes(mailbox), [])

    async def test_an_empty_range_hands_back_the_last_uid_and_is_filtered_out(self):
        # A real server answers ``UID 6:*`` with UID 5 when nothing follows; it must not count.
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            self.assertEqual(await mail.MailClient(ACCOUNT).unseen_after(9), [])
            self.assertEqual(await mail.MailClient(ACCOUNT).unseen_after(100), [])
        self.assertEqual(mailbox.searches, [("UID", "10:*", "UNSEEN"), ("UID", "101:*", "UNSEEN")])

    async def test_the_oldest_option_keeps_the_lowest_uids_for_paging(self):
        # The poller takes mail in arrival order, so a capped poll must not skip the older UIDs.
        mailbox = FakeMailbox({uid: f"Subject: {uid}\r\n\r\nHej\r\n" for uid in range(1, 301)},
                              unseen=set(range(1, 301)))
        with fake_imap(mailbox):
            oldest = await mail.MailClient(ACCOUNT).unseen_after(0, limit=3, oldest=True)
            newest = await mail.MailClient(ACCOUNT).unseen_after(0, limit=3)
        self.assertEqual(oldest, [3, 2, 1])
        self.assertEqual(newest, [300, 299, 298])

    async def test_the_cap_is_honoured_by_the_newest_messages(self):
        mailbox = FakeMailbox({uid: f"Subject: {uid}\r\n\r\nHej\r\n" for uid in range(1, 301)},
                              unseen=set(range(1, 301)))
        with fake_imap(mailbox):
            found = await mail.MailClient(ACCOUNT).unseen_after(0, limit=3)
            default = await mail.MailClient(ACCOUNT).unseen_after(0)
        self.assertEqual(found, [300, 299, 298])
        self.assertEqual(len(default), 200)
        self.assertEqual(default[0], 300)

    async def test_the_limit_is_held_to_one_and_two_hundred(self):
        mailbox = FakeMailbox({uid: f"Subject: {uid}\r\n\r\nHej\r\n" for uid in range(1, 301)},
                              unseen=set(range(1, 301)))
        with fake_imap(mailbox):
            capped = await mail.MailClient(ACCOUNT).unseen_after(0, limit=500)
            negative = await mail.MailClient(ACCOUNT).unseen_after(0, limit=-5)
            zero = await mail.MailClient(ACCOUNT).unseen_after(0, limit=0)
            odd = await mail.MailClient(ACCOUNT).unseen_after(0, limit=True)
        self.assertEqual(len(capped), 200)
        self.assertEqual(capped[0], 300)
        self.assertEqual(negative, [300])
        self.assertEqual(zero, [300])
        self.assertEqual(len(odd), 200)
        self.assertEqual(mail.unseen_cap(None), 200)
        self.assertEqual(mail.unseen_cap("50"), 200)
        self.assertEqual(mail.unseen_cap(-1), 1)
        self.assertEqual(mail.unseen_cap(1000), 200)

    async def test_a_uid_that_is_not_a_whole_number_is_refused(self):
        mailbox = FakeMailbox()
        client = mail.MailClient(ACCOUNT)
        with fake_imap(mailbox):
            for bad in (-1, True, "9", 2**32 - 1):
                with self.assertRaises(ValueError, msg=bad):
                    await client.unseen_after(bad)
        self.assertEqual(mailbox.calls, [])

    async def test_the_largest_uid_asks_for_nothing_new(self):
        self.assertEqual(mail.uid_range(0), "1:*")
        self.assertEqual(mail.uid_range(1), "2:*")
        self.assertEqual(mail.uid_range(2**32 - 3), f"{2**32 - 2}:*")
        self.assertEqual(mail.uid_range(2**32 - 2), f"{2**32 - 1}:{2**32 - 1}")
        for bad in (-1, True, "5", 2**32 - 1, 5.0):
            with self.assertRaises(ValueError, msg=bad):
                mail.uid_range(bad)


class HeadersAndRawTests(unittest.IsolatedAsyncioTestCase):
    async def test_headers_come_from_one_batched_fetch_of_the_given_uids(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            rows = await mail.MailClient(ACCOUNT).headers([9, 7])
        self.assertEqual([(row["uid"], row["unread"]) for row in rows], [(9, True), (7, False)])
        self.assertEqual(rows[0]["to"], "me@example.dk")
        self.assertEqual(mailbox.fetched, [((9, 7), mail.FETCH_HEADERS)])

    async def test_fetch_raw_reads_the_whole_message_with_peek_only(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            raw = await mail.MailClient(ACCOUNT).fetch_raw(9)
        self.assertIn(b"Subject: =?UTF-8?Q?Din_ordre", raw)
        bodies = [item for _, item in mailbox.fetched if item == mail.FETCH_MESSAGE]
        self.assertEqual(len(bodies), 1)
        self.assertIn("BODY.PEEK[]", bodies[0])
        self.assertNotIn("BODY[]", bodies[0])
        self.assertEqual(writes(mailbox), [])

    async def test_a_message_larger_than_the_cap_is_read_as_its_header_and_first_part(self):
        # 03 §3.3.1: above the cap the message is still classified, from its header and the
        # start of its body; it is never mistaken for a gone message.
        mailbox = LargeMailbox({9: LARGE}, size=30 * 1024 * 1024)
        with fake_imap(mailbox):
            raw = await mail.MailClient(ACCOUNT).fetch_raw(9)
        self.assertIsInstance(raw, mail.ClippedMessage)
        self.assertIn(b"Subject: Huge scan attached", raw)
        self.assertIn(b"Please sign the attached contract", raw)
        # The size, the header and the clipped start of the body; never the whole message.
        self.assertEqual(mailbox.fetched, [(9, mail.FETCH_SIZE), (9, mail.FETCH_HEADER),
                                           (9, mail.FETCH_TEXT_START)])
        self.assertNotIn(mail.FETCH_MESSAGE, [item for _, item in mailbox.fetched])
        self.assertTrue(all("PEEK" in item for _, item in mailbox.fetched[1:]))
        self.assertEqual(writes(mailbox), [])

    async def test_a_gone_large_message_is_still_none(self):
        mailbox = LargeMailbox({9: LARGE}, size=30 * 1024 * 1024)
        with fake_imap(mailbox):
            self.assertIsNone(await mail.MailClient(ACCOUNT).fetch_raw(404))

    async def test_a_message_read_to_the_end_past_the_cap_is_clipped_not_dropped(self):
        mailbox = FakeMailbox({9: LARGE})
        client = mail.MailClient(ACCOUNT)
        with fake_imap(mailbox), mock.patch.object(mail, "message_size", lambda *_: None):
            raw = await client.fetch_raw(9, max_bytes=10)
        self.assertIsInstance(raw, mail.ClippedMessage)
        self.assertIn(b"Subject: Huge scan attached", raw)

    async def test_a_gone_message_is_none_and_not_an_error(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            self.assertIsNone(await mail.MailClient(ACCOUNT).fetch_raw(404))
            self.assertIsNone(await mail.MailClient(ACCOUNT).flags(404))

    async def test_flags_name_the_seen_flag_of_one_message(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            self.assertEqual(await mail.MailClient(ACCOUNT).flags(9), set())
            self.assertEqual(await mail.MailClient(ACCOUNT).flags(7), {"\\seen"})
        self.assertEqual(mailbox.fetched, [(9, mail.FETCH_FLAGS), (7, mail.FETCH_FLAGS)])
        self.assertEqual(writes(mailbox), [])


class MailboxChangedTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_watched_mailbox_whose_uidvalidity_moved_raises_mailbox_changed(self):
        mailbox = FakeMailbox(uidvalidity=8)
        with fake_imap(mailbox):
            scope = mail.MailClient(ACCOUNT).session(lambda client: mail.MailClient(ACCOUNT).scope(client))
        mailbox.uidvalidity = 9
        watched = mail.MailClient(ACCOUNT, scope)
        with fake_imap(mailbox):
            with self.assertRaises(mail.MailboxChanged) as raised:
                await watched.search_page(after_uid=5)
        self.assertIsInstance(raised.exception, LookupError)
        self.assertEqual(writes(mailbox), [])


class ReadOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_read_leaves_the_folder_read_only_and_sends_no_store(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            client = mail.MailClient(ACCOUNT)
            await client.search()
            await client.status()
            await client.unseen_after(3)
            await client.headers([9, 7])
            await client.fetch_raw(9)
            await client.flags(9)
            await client.read(9)
        self.assertEqual(writes(mailbox), [])
        opens = [call for call in mailbox.calls if call[0] == "select"]
        self.assertEqual(len(opens), 7)
        self.assertTrue(all(call[2] is True for call in opens), opens)


class MarkSeenTests(unittest.IsolatedAsyncioTestCase):
    async def test_mark_seen_sends_exactly_one_single_uid_store(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            await mail.MailClient(ACCOUNT).mark_seen(9, 8)
        self.assertEqual(mailbox.stores, [("9", "+FLAGS.SILENT (\\Seen)")])
        self.assertEqual(len(writes(mailbox)), 1)
        self.assertIn(("select", "INBOX", False), mailbox.calls)
        self.assertNotIn(("select", "INBOX", True), mailbox.calls)
        self.assertNotIn(9, mailbox.unseen)
        self.assertEqual(mailbox.calls[-1], ("logout",))

    async def test_mark_unseen_clears_the_same_flag_on_the_same_one_uid(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            await mail.MailClient(ACCOUNT).mark_unseen(7, 8)
        self.assertEqual(mailbox.stores, [("7", "-FLAGS.SILENT (\\Seen)")])
        self.assertEqual(len(writes(mailbox)), 1)
        self.assertIn(7, mailbox.unseen)

    async def test_a_changed_uidvalidity_raises_and_nothing_is_written(self):
        mailbox = FakeMailbox(uidvalidity=9)
        client = mail.MailClient(ACCOUNT)
        with fake_imap(mailbox), self.assertRaises(mail.MailboxChanged) as raised:
            await client.mark_seen(9, 8)
        self.assertIsInstance(raised.exception, LookupError)
        self.assertEqual(writes(mailbox), [])
        with fake_imap(mailbox), self.assertRaises(mail.MailboxChanged):
            await client.mark_unseen(9, 8)
        self.assertEqual(writes(mailbox), [])

    async def test_an_unknown_uidvalidity_is_never_assumed_to_match(self):
        class Silent(FakeMailbox):
            def server(self, *, secure: bool):
                connection = super().server(secure=secure)

                def response(code):
                    return code, [None]

                return type("Unsigned", (connection,), {"response": lambda self, code: response(code)})

        mailbox = Silent()
        with fake_imap(mailbox), self.assertRaises(mail.MailboxChanged):
            await mail.MailClient(ACCOUNT).mark_seen(9, 8)
        self.assertEqual(writes(mailbox), [])

    async def test_a_refused_store_is_a_clear_lookup_error(self):
        mailbox = FakeMailbox(refuse="store")
        with fake_imap(mailbox), self.assertRaises(LookupError) as raised:
            await mail.MailClient(ACCOUNT).mark_seen(9, 8)
        self.assertEqual(str(raised.exception), mail.FLAG_FAILED)
        self.assertNotIsInstance(raised.exception, mail.MailboxChanged)

    async def test_the_password_reaches_only_the_login_and_never_a_command(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            await mail.MailClient(ACCOUNT).mark_seen(9, 8)
        self.assertEqual(mailbox.passwords, [PASSWORD])
        for call in mailbox.calls:
            self.assertNotIn(PASSWORD, str(call))

    async def test_mark_seen_without_a_uidvalidity_is_refused_and_writes_nothing(self):
        mailbox = FakeMailbox()
        client = mail.MailClient(ACCOUNT)
        with fake_imap(mailbox):
            with self.assertRaises(mail.MailboxChanged):
                await client.mark_seen(9, None)
            with self.assertRaises(mail.MailboxChanged):
                await client.mark_unseen(9, None)
            with self.assertRaises(TypeError):
                await client.mark_seen(9)
        self.assertEqual(writes(mailbox), [])

    async def test_a_uid_that_is_not_a_positive_whole_number_is_never_stored(self):
        mailbox = FakeMailbox()
        client = mail.MailClient(ACCOUNT)
        with fake_imap(mailbox):
            for bad in (0, -1, True, "9", 2**32 - 1):
                with self.assertRaises(mail.MailboxChanged, msg=bad):
                    await client.mark_seen(bad, 8)
        self.assertEqual(writes(mailbox), [])

    def test_the_write_helper_is_private_and_names_exactly_one_operation(self):
        # No public method takes an operation string, and no helper builds one from outside.
        self.assertFalse(hasattr(mail.MailClient, "change_flags"))
        self.assertFalse(hasattr(mail, "store_flag"))
        self.assertTrue(hasattr(mail, "store_seen_flag"))
        for seen, expected in ((True, f"+FLAGS.SILENT ({mail.SEEN})"),
                               (False, f"-FLAGS.SILENT ({mail.SEEN})")):
            sent: list[tuple] = []
            client = SimpleNamespace(uid=record(sent), response=lambda code: (code, [b"8"]))
            mail.store_seen_flag(client, 9, 8, seen=seen)
            self.assertEqual(sent, [("STORE", "9", expected)])
        self.assertRegex(f"+FLAGS.SILENT ({mail.SEEN})", r"^\+FLAGS\.SILENT \(\\Seen\)$")
        self.assertEqual(mail.SEEN, "\\Seen")


def record(sent: list[tuple]):
    """An ``uid`` stand-in that records its arguments and answers OK."""
    def uid(*arguments):
        sent.append(arguments)
        return "OK", []

    return uid


class StrictUidvalidityTests(unittest.TestCase):
    def test_a_missing_uidvalidity_is_a_mailbox_change(self):
        sent: list[tuple] = []
        client = SimpleNamespace(uid=record(sent), response=lambda code: (code, [None]))
        with self.assertRaises(mail.MailboxChanged):
            mail.store_seen_flag(client, 9, None, seen=True)
        self.assertEqual(sent, [])


@pytest.mark.skipif(not DATABASE, reason="requires the disposable test database")
class AccountByIdTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_named_account_is_found_with_its_secret_decrypted(self):
        owner = f"mailtriage-fixture-{uuid4()}"
        box = SecretBox(Fernet.generate_key().decode())
        engine = create_async_engine(database_url())
        account_id = await self.create(engine, box, owner)
        try:
            self.assertEqual(await mail.account_by_id(engine, box, account_id), ACCOUNT)
        finally:
            await self.cleanup(engine, owner)

    async def test_a_missing_other_kind_or_switched_off_account_is_not_a_mailbox(self):
        owner = f"mailtriage-fixture-{uuid4()}"
        box = SecretBox(Fernet.generate_key().decode())
        engine = create_async_engine(database_url())
        account_id = await self.create(engine, box, owner)
        try:
            with pytest.raises(mail.NoMailbox):
                await mail.account_by_id(engine, box, account_id + 100_000)
            async with engine.begin() as connection:
                await connection.execute(text("UPDATE person_accounts SET enabled = false WHERE id = :id"),
                                         {"id": account_id})
            with pytest.raises(mail.NoMailbox):
                await mail.account_by_id(engine, box, account_id)
            async with engine.begin() as connection:
                await connection.execute(text("UPDATE person_accounts SET kind = 'caldav' WHERE id = :id"),
                                         {"id": account_id})
            with pytest.raises(mail.NoMailbox):
                await mail.account_by_id(engine, box, account_id)
        finally:
            await self.cleanup(engine, owner)

    async def test_a_secret_the_box_cannot_read_is_not_guessed_and_never_shown(self):
        owner = f"mailtriage-fixture-{uuid4()}"
        box = SecretBox(Fernet.generate_key().decode())
        engine = create_async_engine(database_url())
        account_id = await self.create(engine, box, owner)
        try:
            for other in (SecretBox(Fernet.generate_key().decode()), None):
                with pytest.raises(LookupError) as raised:
                    await mail.account_by_id(engine, other, account_id)
                self.assertEqual(str(raised.value), mail.UNREADABLE)
                self.assertNotIsInstance(raised.value, mail.NoMailbox)
                self.assertNotIn(PASSWORD, str(raised.value))
        finally:
            await self.cleanup(engine, owner)

    async def test_the_triage_client_reads_the_account_it_was_given(self):
        owner = f"mailtriage-fixture-{uuid4()}"
        box = SecretBox(Fernet.generate_key().decode())
        engine = create_async_engine(database_url())
        account_id = await self.create(engine, box, owner)
        mailbox = FakeMailbox()
        try:
            client = mail.MailClient(await mail.account_by_id(engine, box, account_id))
            with fake_imap(mailbox):
                await client.mark_seen(9, 8)
            self.assertEqual(mailbox.calls[0], ("connect", "ssl", HOST, 993))
            self.assertEqual(mailbox.calls[1], ("login", USER))
            self.assertEqual(mailbox.passwords, [PASSWORD])
            self.assertNotIn(PASSWORD, json.dumps(mailbox.stores))
        finally:
            await self.cleanup(engine, owner)

    async def create(self, engine, box, owner: str) -> int:
        from biflok.accounts import AccountStore, NewAccount

        async with engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Mailtriage fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": owner})
        account = await AccountStore(engine, box).create(NewAccount(
            person_key=owner, kind="imap", label="Mail",
            config={"host": HOST, "username": USER}, secret=PASSWORD,
        ))
        return account.id

    async def cleanup(self, engine, owner: str) -> None:
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": owner})
        await engine.dispose()
