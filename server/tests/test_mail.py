"""The mail tools against a fake IMAP server: what is searched, read and refused.

C6 of the personal-assistant plan. No test here opens a real connection: ``imaplib``'s two
constructors are replaced for the length of each test by a fake that answers with three
fixture messages and records every command it was sent, so a test can read exactly what a
real server would have seen. The fixture messages are strings in this file: one plain
message whose sender and folded subject are RFC 2047 encoded, one quoted-printable invoice
in a Latin-1 charset, and one newsletter that carries only HTML. A few tests read the
person's account from the disposable database, because the password a turn logs in with is
a real ``person_accounts`` row sealed by the deployment's box.
"""

from __future__ import annotations

from contextlib import contextmanager, ExitStack
from datetime import UTC, date, datetime, timedelta
import imaplib
import inspect
import json
import logging
import os
from pathlib import Path
import re
from types import SimpleNamespace
import time
import unittest
from unittest import mock
from uuid import uuid4

from cryptography.fernet import Fernet
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import mail, pipeline
from biflok.accounts import DEFAULT_IMAP_PORT, AccountChange, AccountStore, NewAccount
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.db import database_url
from biflok.identity import Principal
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.settings_store import SecretBox
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.mail import KEYWORDS, ReadArguments, SearchArguments, mail_tools
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
HOST = "mail.example"
USER = "me@example.dk"
PASSWORD = "fixture-mail-app-password"
ACCOUNT = mail.MailAccount(HOST, DEFAULT_IMAP_PORT, True, USER, mail.DEFAULT_FOLDER, PASSWORD)

# One plain message: an encoded sender name, and a subject folded across two encoded words.
PLAIN = (
    "Date: Wed, 9 Dec 2026 08:15:00 +0100\r\n"
    "From: =?UTF-8?B?S8O4Ym1hbmQ=?= <shop@example.dk>\r\n"
    "To: me@example.dk\r\n"
    "Subject: =?UTF-8?Q?Din_ordre_=C3=A6r?=\r\n"
    " =?UTF-8?Q?_p=C3=A5_vej?=\r\n"
    "Message-ID: <plain-9@example.dk>\r\n"
    "MIME-Version: 1.0\r\n"
    "Content-Type: text/plain; charset=utf-8\r\n"
    "Content-Transfer-Encoding: 8bit\r\n"
    "\r\n"
    "Hej Emil,\r\n"
    "\r\n"
    "Din ordre er pakket og sendt.   \r\n"
    "\r\n"
    "\r\n"
    "Mvh\r\n"
    "Købmanden\r\n"
)

# One quoted-printable invoice in a Danish Latin-1 mailbox, subject encoded the same way.
INVOICE = (
    "Date: Tue, 8 Dec 2026 09:00:00 +0100\r\n"
    "From: bank@example.dk\r\n"
    "Subject: =?UTF-8?Q?En_ny_faktura_fra_banken?=\r\n"
    "Message-ID: <invoice-7@example.dk>\r\n"
    "MIME-Version: 1.0\r\n"
    "Content-Type: text/plain; charset=iso-8859-1\r\n"
    "Content-Transfer-Encoding: quoted-printable\r\n"
    "\r\n"
    "K=E6re Emil,\r\n"
    "Der ligger en ny faktura. Bel=F8bet er 1.234,56 kr.\r\n"
)

# One newsletter that carries no plain part at all, and nothing worth keeping in its head.
NEWSLETTER = (
    "From: news@example.dk\r\n"
    "Subject: Ugens nyheder\r\n"
    "Message-ID: <newsletter-4@example.dk>\r\n"
    "MIME-Version: 1.0\r\n"
    "Content-Type: text/html; charset=utf-8\r\n"
    "\r\n"
    '<html><head><style>p{color:red}</style><title>Nyt fra butikken</title></head>\r\n'
    "<body><h1>Ugens nyheder</h1>\r\n"
    "<p>Der er <b>tilbud</b> p&aring; kaffe.</p>\r\n"
    "<script>alert('spor')</script>\r\n"
    "<ul><li>Kaffe</li><li>Te</li></ul></body></html>\r\n"
)

MESSAGES = {4: NEWSLETTER, 7: INVOICE, 9: PLAIN}
UNSEEN = {4, 9}
LONG = "Formanden for bestyrelsen bad om ordet. " * 200


class FakeMailbox:
    """An IMAP server that answers from fixture messages and records every command."""

    def __init__(self, messages: dict[int, str] | None = None, *, answered=None,
                 unseen=None, refuse: str | None = None, status: str = "OK",
                 slow: float = 0, folders=None, uidvalidity: int = 8,
                 uidnext: int | None = None) -> None:
        self.messages = dict(MESSAGES if messages is None else messages)
        self.answered = list(self.messages if answered is None else answered)
        self.unseen = set(UNSEEN if unseen is None else unseen)
        self.refuse = refuse
        self.status = status
        self.slow = slow
        self.uidvalidity = uidvalidity
        # UIDNEXT is one past the highest UID unless the test names another value.
        self.uidnext = uidnext if uidnext is not None else max(self.messages, default=0) + 1
        self.calls: list[tuple] = []
        self.passwords: list[str] = []
        # Server capabilities a move/delete checks; MOVE and UIDPLUS unless a test drops them.
        self.capabilities = ("IMAP4REV1", "MOVE", "UIDPLUS")
        # Where moved messages went: (uid, target folder).
        self.moved: list[tuple[int, str]] = []
        self.deleted: set[int] = set()
        # LIST lines as a server sends them: quoted, bare, modified UTF-7 and not selectable.
        self.folders = list(folders) if folders is not None else [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Sent) "/" "Sent Items"',
            b'(\\HasNoChildren) "/" Archive',
            b'(\\HasNoChildren) "/" "Sendt &AOY-ldre"',
            b'(\\Noselect \\HasChildren) "/" "[Gmail]"',
        ]

    def server(self, *, secure: bool):
        mailbox = self

        class Connection:
            error = imaplib.IMAP4.error

            @property
            def capabilities(self):
                return mailbox.capabilities

            def __init__(self, host, port=None, timeout=None):
                mailbox.calls.append(("connect", "ssl" if secure else "plain", host, port))
                if mailbox.refuse == "connect":
                    raise OSError("fixture refusal")

            def login(self, username, password):
                mailbox.calls.append(("login", username))
                mailbox.passwords.append(password)
                if mailbox.slow:
                    time.sleep(mailbox.slow)
                if mailbox.refuse == "login":
                    raise imaplib.IMAP4.error("AUTHENTICATIONFAILED fixture refusal")
                return "OK", [b"logged in"]

            def list(self, directory='""', pattern="*"):
                mailbox.calls.append(("list",))
                return "OK", list(mailbox.folders)

            def select(self, folder="INBOX", readonly=False):
                mailbox.calls.append(("select", folder, readonly))
                if mailbox.refuse == "select":
                    return "NO", [b"no such folder"]
                return "OK", [b"3"]

            def response(self, code):
                mailbox.calls.append(("response", code))
                value = mailbox.uidvalidity if code == "UIDVALIDITY" else mailbox.uidnext
                return code, [str(value).encode()]

            def uid(self, command, *arguments):
                mailbox.calls.append(("uid", command, *arguments))
                if mailbox.refuse == command.casefold():
                    raise imaplib.IMAP4.error(f"fixture refusal for {command}")
                if command == "SEARCH":
                    if mailbox.status != "OK":
                        return mailbox.status, [b"search fixture failed"]
                    return "OK", [mailbox.search_answer(*arguments)]
                if command == "STORE":
                    return mailbox.store(*arguments)
                if command in ("MOVE", "COPY"):
                    number = int(arguments[0])
                    if number not in mailbox.messages:
                        return "NO", [b"no such message"]
                    mailbox.moved.append((number, arguments[1]))
                    if command == "MOVE":
                        mailbox.messages.pop(number)
                    return "OK", [b"done"]
                if command == "EXPUNGE":
                    return mailbox.expunge(arguments[0])
                if arguments[1] == mail.FETCH_CACHE:
                    return "OK", [mailbox.fetch(*arguments), b")"]
                if arguments[1] == mail.FETCH_MESSAGE:
                    return "OK", [mailbox.fetch(*arguments), b")"]
                if arguments[1] == mail.FETCH_SIZE:
                    return "OK", mailbox.fetch_size(arguments[0])
                if arguments[1] == mail.FETCH_FLAGS:
                    return "OK", mailbox.fetch_flags(arguments[0])
                return "OK", mailbox.fetch_headers(arguments[0])

            def expunge(self):
                mailbox.calls.append(("expunge",))
                return mailbox.expunge(None)

            def append(self, folder, flags, date_time, message):
                mailbox.calls.append(("append", folder, flags, date_time, message))
                if mailbox.refuse == "append":
                    return "NO", [b"append fixture refusal"]
                return "OK", [b"APPEND completed"]

            def logout(self):
                mailbox.calls.append(("logout",))
                return "BYE", [b"bye"]

        return Connection

    def fetch(self, uid, item) -> tuple[bytes, bytes]:
        """One message's headers, or its whole source, as an untagged FETCH answer."""
        number = uid if isinstance(uid, int) else int(uid)
        raw = (self.messages.get(number) or "").encode("utf-8")
        if item == mail.FETCH_MESSAGE:
            return f"1 (UID {number} BODY[] {{{len(raw)}}}".encode(), raw
        if item == mail.FETCH_CACHE:
            seen = "" if number in self.unseen else "\\Seen"
            return (f"1 (UID {number} FLAGS ({seen}) BODY[] {{{len(raw)}}}".encode(), raw)
        block = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
        flags = "" if number in self.unseen else "\\Seen"
        metadata = (f"1 (UID {number} FLAGS ({flags}) "
                    f"BODY[HEADER.FIELDS (DATE FROM TO SUBJECT MESSAGE-ID)] {{{len(block)}}}")
        return metadata.encode(), block

    def fetch_headers(self, uids: str) -> list:
        """Several messages' headers in one answer, laid out the way imaplib returns it.

        Odd uids put FLAGS and BODYSTRUCTURE before the header literal, even ones after
        it, as servers differ; a uid the mailbox does not hold is simply not answered.
        """
        answer: list = []
        for sequence, uid in enumerate((int(uid) for uid in uids.split(",")), start=1):
            raw = (self.messages.get(uid) or "").encode("utf-8")
            if not raw:
                continue
            block = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
            flags = "" if uid in self.unseen else "\\Seen"
            structure = structure_of(raw)
            literal = f"BODY[HEADER.FIELDS (DATE FROM TO SUBJECT MESSAGE-ID)] {{{len(block)}}}"
            if uid % 2:
                head = f"{sequence} (UID {uid} FLAGS ({flags}) BODYSTRUCTURE {structure} {literal}"
                answer.extend([(head.encode(), block), b")"])
            else:
                head = f"{sequence} (UID {uid} {literal}"
                answer.extend([(head.encode(), block),
                               f" FLAGS ({flags}) BODYSTRUCTURE {structure})".encode()])
        return answer

    def search_answer(self, *criteria: str) -> bytes:
        """The UNSEEN answer honours ``UID n:*`` like a real server: the last UID when empty."""
        if len(criteria) >= 2 and criteria[0] == "UID" and criteria[1].endswith(":*"):
            start = int(criteria[1][:-2])
            unseen = "UNSEEN" in criteria[2:]
            found = sorted((uid for uid in self.messages if uid >= start and (not unseen or uid in self.unseen)),
                           reverse=True)
            if not found and self.messages:
                found = [max(self.messages)]
            return " ".join(str(uid) for uid in found).encode()
        return " ".join(str(uid) for uid in self.answered).encode()

    def store(self, uid: str, operation: str) -> tuple[str, list[bytes]]:
        """Apply one ``+FLAGS.SILENT``/``-FLAGS.SILENT`` to one UID and answer as a server does.

        A server given a sequence it does not hold (a UID range would read as one) refuses it.
        """
        if not uid.isdigit():
            return "NO", [b"no such message"]
        number = int(uid)
        if self.refuse == "store" or number not in self.messages:
            return "NO", [b"store fixture refusal"]
        setting = "+" if operation.startswith("+") else "-"
        if "\\Deleted" in operation:
            if setting == "+":
                self.deleted.add(number)
            else:
                self.deleted.discard(number)
            return "OK", [f"{number} (UID {number})".encode()]
        if setting == "+":
            self.unseen.discard(number)
        else:
            self.unseen.add(number)
        return "OK", [f"{number} (UID {number})".encode()]

    def expunge(self, uid: str | None) -> tuple[str, list[bytes]]:
        """Drop the ``\\Deleted`` messages: the one UID named, or all of them."""
        gone = [number for number in self.deleted if uid is None or str(number) == uid]
        for number in gone:
            self.messages.pop(number, None)
            self.deleted.discard(number)
        return "OK", [b"expunged"]

    def fetch_size(self, uid) -> list[bytes]:
        number = int(uid)
        if number not in self.messages:
            return [b""]
        return [f"1 (UID {number} RFC822.SIZE {len(self.messages[number].encode())})".encode()]

    def fetch_flags(self, uid) -> list[bytes]:
        number = int(uid)
        if number not in self.messages:
            return [b""]
        flags = "" if number in self.unseen else "\\Seen"
        return [f"1 (UID {number} FLAGS ({flags}))".encode()]

    @property
    def stores(self) -> list[tuple[str, str]]:
        """Every STORE sent, as ``(uid, operation)``, so a test can see there was only one."""
        return [(call[2], call[3]) for call in self.calls if call[0] == "uid" and call[1] == "STORE"]

    @property
    def searches(self) -> list[tuple]:
        return [call[2:] for call in self.calls if call[0] == "uid" and call[1] == "SEARCH"]

    @property
    def fetched(self) -> list[tuple]:
        return [(int(call[2]) if call[2].isdigit() else tuple(int(uid) for uid in call[2].split(",")),
                 call[3]) for call in self.calls if call[0] == "uid" and call[1] == "FETCH"]

    @property
    def selected(self) -> list[str]:
        return [call[1] for call in self.calls if call[0] == "select"]


def structure_of(raw: bytes) -> str:
    """A rough BODYSTRUCTURE: an attachment disposition for each part that names a file."""
    if b"filename=" in raw:
        return ('(("TEXT" "PLAIN" ("CHARSET" "utf-8") NIL NIL "7BIT" 20 1 NIL NIL NIL)'
                '("APPLICATION" "PDF" ("NAME" "faktura.pdf") NIL NIL "BASE64" 12 NIL '
                '("ATTACHMENT" ("FILENAME" "faktura.pdf")) NIL) "MIXED")')
    return '("TEXT" "PLAIN" ("CHARSET" "utf-8") NIL NIL "8BIT" 120 4 NIL NIL NIL)'


@contextmanager
def fake_imap(mailbox: FakeMailbox):
    """Replace imaplib's two constructors for one test, so nothing leaves the machine."""
    with mock.patch("imaplib.IMAP4_SSL", mailbox.server(secure=True)), \
            mock.patch("imaplib.IMAP4", mailbox.server(secure=False)):
        yield mailbox


@contextmanager
def collected_logs():
    """Every record any logger emits, so a password can be looked for in them."""
    records: list[logging.LogRecord] = []

    class Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Collect()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


def adult(role: str = "adult") -> Context:
    return Context(uuid4(), Actor("resident", role), allow_writes=True)


def returning(client):
    async def loader():
        return client

    return loader


def refusing(message: str = mail.MISSING):
    async def loader():
        raise LookupError(message)

    return loader


class Harness:
    """The two mail tools over one fake mailbox, opened for the length of a test."""

    def __init__(self, mailbox: FakeMailbox | None = None, *, account: mail.MailAccount = ACCOUNT,
                 connect=None) -> None:
        self.mailbox = FakeMailbox() if mailbox is None else mailbox
        self.stack = ExitStack()
        self.registry = Registry(mail_tools(
            connect if connect is not None else returning(mail.MailClient(account)),
        ))
        self.executor = Executor(self.registry, MemoryLedger(), Approvals(b"fixture-key"))

    def __enter__(self) -> "Harness":
        self.stack.enter_context(fake_imap(self.mailbox))
        return self

    def __exit__(self, *_):
        self.stack.close()

    async def invoke(self, tool: str, arguments: dict | None = None, *, context: Context | None = None):
        return await self.executor.invoke(tool, arguments or {}, context or adult(), Budget())


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_criteria_reach_the_server_and_the_newest_message_comes_first(self):
        with Harness() as harness:
            decision = await harness.invoke("mail.search", {
                "from": "bank", "subject": "faktura", "since": "2026-12-01", "unread": True,
            })
        self.assertEqual(decision.status, "read")
        self.assertEqual(harness.mailbox.searches,
                         [("FROM", '"bank"', "SUBJECT", '"faktura"', "SINCE", "01-Dec-2026", "UNSEEN")])
        self.assertEqual([message["uid"] for message in decision.data["messages"]], [9, 7, 4])
        self.assertEqual(decision.data["count"], 3)

    async def test_the_sender_and_the_subject_are_quoted_so_a_server_reads_one_word(self):
        with Harness() as harness:
            await harness.invoke("mail.search", {"from": 'the "bank" of Denmark', "subject": "din faktura",
                                                 "since": "2026-12-01"})
        self.assertEqual(harness.mailbox.searches,
                         [("FROM", '"the bank of Denmark"', "SUBJECT", '"din faktura"', "SINCE", "01-Dec-2026")])

    async def test_each_row_carries_the_decoded_headers_and_whether_it_is_unread(self):
        with Harness() as harness:
            messages = (await harness.invoke("mail.search")).data["messages"]
        self.assertEqual(set(messages[0]), {"uid", "date", "from", "to", "subject", "unread",
                                            "message_id", "has_attachments"})
        self.assertEqual(messages[0], {
            "uid": 9,
            "date": "Wed, 09 Dec 2026 08:15:00 +0100",
            "from": "Købmand <shop@example.dk>",
            "to": "me@example.dk",
            "subject": "Din ordre ær på vej",
            "unread": True,
            "message_id": "<plain-9@example.dk>",
            "has_attachments": False,
        })
        # The invoice is already read, and a message without a Date header says so with "".
        self.assertEqual([(message["uid"], message["unread"]) for message in messages],
                         [(9, True), (7, False), (4, True)])
        self.assertEqual(messages[2]["date"], "")
        self.assertEqual(messages[1]["subject"], "En ny faktura fra banken")

    async def test_a_search_that_finds_nothing_is_an_empty_list(self):
        with Harness(FakeMailbox(answered=[])) as harness:
            decision = await harness.invoke("mail.search", {"subject": "findes ikke", "since": "2026-01-01"})
        self.assertEqual(decision.data, {"count": 0, "messages": []})

    async def test_a_header_a_message_does_not_carry_reads_as_an_empty_string(self):
        mailbox = FakeMailbox({3: "Subject: Hej\r\n\r\nHej med dig\r\n"}, unseen=set())
        with Harness(mailbox) as harness:
            messages = (await harness.invoke("mail.search")).data["messages"]
        self.assertEqual(messages, [{"uid": 3, "date": "", "from": "", "to": "", "subject": "Hej",
                                     "unread": False, "message_id": "", "has_attachments": False}])

    async def test_twenty_messages_are_reported_unless_more_are_asked_for_and_fifty_at_most(self):
        mailbox = FakeMailbox({uid: f"Subject: Nummer {uid}\r\n\r\nHej\r\n" for uid in range(1, 61)})
        self.assertEqual(mail.clamped(None), 20)
        self.assertEqual(mail.clamped(0), 1)
        self.assertEqual(mail.clamped(500), 50)
        with Harness(mailbox) as harness:
            self.assertEqual(len((await harness.invoke("mail.search")).data["messages"]), 20)
            asked = await harness.invoke("mail.search", {"limit": 50})
            self.assertEqual(len(asked.data["messages"]), 50)
            self.assertEqual(asked.data["count"], 50)
            self.assertEqual((asked.data["total"], asked.data["next_offset"]), (60, 50))
        # A client called by something other than the tool is held to the same ceiling.
        client = mail.MailClient(ACCOUNT)
        with fake_imap(mailbox):
            self.assertEqual(len(await client.search(limit=99)), 50)

    async def test_the_folder_is_opened_read_only_and_the_connection_is_closed(self):
        with Harness() as harness:
            await harness.invoke("mail.search")
        self.assertEqual(harness.mailbox.calls[0], ("connect", "ssl", HOST, 993))
        self.assertEqual(harness.mailbox.calls[1], ("login", USER))
        self.assertIn(("select", "INBOX", True), harness.mailbox.calls)
        self.assertEqual(harness.mailbox.calls[-1], ("logout",))

    async def test_a_saved_port_tls_setting_and_folder_are_the_ones_used(self):
        account = mail.MailAccount(HOST, 143, False, USER, "Archive", PASSWORD)
        with Harness(account=account) as harness:
            await harness.invoke("mail.search")
        self.assertEqual(harness.mailbox.calls[0], ("connect", "plain", HOST, 143))
        self.assertIn(("select", "Archive", True), harness.mailbox.calls)

    async def test_a_search_fetches_headers_and_never_a_body(self):
        with Harness() as harness:
            await harness.invoke("mail.search")
        # One batched FETCH for every hit, not one round trip per message.
        self.assertEqual(harness.mailbox.fetched, [((9, 7, 4), mail.FETCH_HEADERS)])
        for _, item in harness.mailbox.fetched:
            self.assertEqual(item, mail.FETCH_HEADERS)
            self.assertIn("BODYSTRUCTURE", item)
            self.assertIn("BODY.PEEK[HEADER.FIELDS (DATE FROM TO SUBJECT MESSAGE-ID)]", item)
            self.assertNotIn("BODY[]", item)

    async def test_a_search_the_server_refuses_is_a_clear_lookup_error(self):
        for mailbox, expected in (
            (FakeMailbox(status="NO"), mail.SEARCH_FAILED),
            (FakeMailbox(refuse="search"), mail.SEARCH_FAILED),
            (FakeMailbox(refuse="fetch"), mail.SEARCH_FAILED),
        ):
            with Harness(mailbox) as harness:
                decision = await harness.invoke("mail.search")
            self.assertEqual(decision.data["outcome"], "mail_unavailable", expected)
            self.assertEqual(decision.data["message"], expected)
            self.assertIsNot(decision.verified, True)

    async def test_a_server_that_does_not_answer_in_twenty_seconds_is_given_up_on(self):
        self.assertEqual(mail.TIMEOUT, 20)
        mailbox = FakeMailbox(slow=0.2)
        with mock.patch.object(mail, "TIMEOUT", 0.01), Harness(mailbox) as harness:
            decision = await harness.invoke("mail.search")
        self.assertEqual(decision.data["message"], mail.SLOW)

    async def test_a_server_that_cannot_be_reached_is_its_own_answer(self):
        with Harness(FakeMailbox(refuse="connect")) as harness:
            decision = await harness.invoke("mail.search")
        self.assertEqual(decision.data["message"], mail.UNREACHABLE)
        self.assertNotIn("fixture refusal", json.dumps(decision.data))

    async def test_a_folder_that_cannot_be_opened_is_reported_in_words(self):
        with Harness(FakeMailbox(refuse="select")) as harness:
            decision = await harness.invoke("mail.search")
        self.assertEqual(decision.data["message"],
                         "The mail server could not open the folder INBOX.")


class MailboxCursorTests(unittest.IsolatedAsyncioTestCase):
    async def test_cursor_tracks_account_folder_and_uidvalidity_but_not_password(self):
        class FakeIMAP:
            generation = 8

            def login(self, username, password):
                pass

            def select(self, folder, readonly):
                assert readonly
                return "OK", []

            def response(self, code):
                return code, [str(self.generation if code == "UIDVALIDITY" else 4).encode()]

            def logout(self):
                pass

        imap = FakeIMAP()
        with mock.patch.object(mail.imaplib, "IMAP4_SSL", return_value=imap):
            original = await mail.MailClient(ACCOUNT).cursor()
            self.assertEqual(original.last_uid, 3)
            self.assertEqual((await mail.MailClient(ACCOUNT._replace(secret="different")).cursor()).scope,
                             original.scope)
            self.assertNotEqual((await mail.MailClient(ACCOUNT._replace(username="other")).cursor()).scope,
                                original.scope)
            self.assertNotEqual((await mail.MailClient(ACCOUNT._replace(folder="Archive")).cursor()).scope,
                                original.scope)

            imap.generation += 1
            replacement = await mail.MailClient(ACCOUNT).cursor()
            self.assertNotEqual(replacement.scope, original.scope)
            with self.assertRaisesRegex(LookupError, "mailbox changed"):
                await mail.MailClient(ACCOUNT, original.scope).search_page(after_uid=100)


class ReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_plain_message_is_read_with_its_words(self):
        with Harness() as harness:
            decision = await harness.invoke("mail.read", {"id": 9})
        self.assertEqual(decision.status, "read")
        self.assertEqual(harness.mailbox.fetched, [(9, mail.FETCH_MESSAGE)])
        self.assertEqual(decision.data, {
            "uid": 9,
            "date": "Wed, 09 Dec 2026 08:15:00 +0100",
            "from": "Købmand <shop@example.dk>",
            "subject": "Din ordre ær på vej",
            "message_id": "<plain-9@example.dk>",
            "text": "Hej Emil,\n\nDin ordre er pakket og sendt.\n\nMvh\nKøbmanden",
            "truncated": False,
            "attachments": [],
        })

    async def test_a_quoted_printable_message_is_decoded_with_its_own_charset(self):
        with Harness() as harness:
            decision = await harness.invoke("mail.read", {"id": 7})
        self.assertEqual(decision.data["text"],
                         "Kære Emil,\nDer ligger en ny faktura. Beløbet er 1.234,56 kr.")

    async def test_an_html_only_message_is_read_back_as_words(self):
        with Harness() as harness:
            decision = await harness.invoke("mail.read", {"id": 4})
        body = decision.data["text"]
        self.assertIn("Ugens nyheder", body)
        self.assertIn("Der er tilbud på kaffe.", body)
        self.assertIn("Kaffe", body)
        for unwanted in ("<", ">", "alert", "color:red", "Nyt fra butikken"):
            self.assertNotIn(unwanted, body, unwanted)

    async def test_a_long_message_is_cut_to_four_kilobytes(self):
        mailbox = FakeMailbox({5: f"Subject: Langt\r\n\r\n{LONG}\r\n"}, unseen=set())
        with Harness(mailbox) as harness:
            decision = await harness.invoke("mail.read", {"id": 5})
        self.assertTrue(decision.data["truncated"])
        self.assertLessEqual(len(decision.data["text"].encode()), mail.MAX_TEXT)
        self.assertTrue(decision.data["text"].startswith("Formanden for bestyrelsen"))

    async def test_a_short_message_is_not_marked_truncated(self):
        mailbox = FakeMailbox({5: "Subject: Kort\r\n\r\nHej\r\n"}, unseen=set())
        with Harness(mailbox) as harness:
            decision = await harness.invoke("mail.read", {"id": 5})
        self.assertFalse(decision.data["truncated"])
        self.assertEqual(decision.data["text"], "Hej")

    async def test_an_attachment_is_never_read_out(self):
        attachment = (
            "From: shop@example.dk\r\n"
            "Subject: Din faktura\r\n"
            "MIME-Version: 1.0\r\n"
            "Content-Type: multipart/mixed; boundary=fixture\r\n"
            "\r\n"
            "--fixture\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            "\r\n"
            "Fakturaen ligger ved.\r\n"
            "--fixture\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            "Content-Disposition: attachment; filename=faktura.txt\r\n"
            "\r\n"
            "ATTACHMENT-FIXTURE-BODY\r\n"
            "--fixture\r\n"
            "Content-Type: application/pdf; name=faktura.pdf\r\n"
            "Content-Disposition: attachment; filename=faktura.pdf\r\n"
            "\r\n"
            "JVBERi0xLjQK\r\n"
            "--fixture--\r\n"
        )
        with Harness(FakeMailbox({6: attachment})) as harness:
            decision = await harness.invoke("mail.read", {"id": 6})
        self.assertEqual(decision.data["text"], "Fakturaen ligger ved.")
        self.assertNotIn("ATTACHMENT-FIXTURE-BODY", json.dumps(decision.data))
        # The one fetch the tool makes is the message itself, not a part of it.
        self.assertEqual(harness.mailbox.fetched, [(6, mail.FETCH_MESSAGE)])

    async def test_reading_one_message_never_marks_it_seen(self):
        with Harness() as harness:
            await harness.invoke("mail.read", {"id": 9})
        for call in harness.mailbox.calls:
            self.assertNotIn("BODY[", str(call).replace("BODY.PEEK[", ""))
            self.assertNotIn("STORE", str(call).upper())
        self.assertIn(("select", "INBOX", True), harness.mailbox.calls)

    async def test_a_message_that_is_not_in_the_mailbox_says_so(self):
        with Harness() as harness:
            decision = await harness.invoke("mail.read", {"id": 404})
        self.assertEqual(decision.data, {"outcome": "mail_unavailable", "message": mail.NOT_FOUND})

    async def test_a_message_the_server_cannot_hand_over_is_a_clear_lookup_error(self):
        with Harness(FakeMailbox(refuse="fetch")) as harness:
            decision = await harness.invoke("mail.read", {"id": 9})
        self.assertEqual(decision.data["message"], mail.READ_FAILED)


class AccountTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_person_without_a_mail_account_is_told_to_connect_one(self):
        for connect in (returning(None), refusing()):
            with Harness(connect=connect) as harness:
                decision = await harness.invoke("mail.search")
            self.assertEqual(decision.data, {"outcome": "mail_unavailable", "message": mail.MISSING})
            self.assertIsNot(decision.verified, True)

    async def test_a_refused_login_is_reported_without_the_password(self):
        mailbox = FakeMailbox(refuse="login")
        with Harness(mailbox) as harness:
            decision = await harness.invoke("mail.search")
        self.assertEqual(decision.data, {"outcome": "mail_unavailable", "message": mail.REJECTED})
        self.assertEqual(mailbox.calls[-1], ("logout",))
        self.assertNotIn(PASSWORD, json.dumps(decision.data))
        self.assertNotIn("AUTHENTICATIONFAILED", json.dumps(decision.data))


class SecretTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_password_never_reaches_a_log_a_result_or_a_message(self):
        mailbox = FakeMailbox()
        with collected_logs() as records, Harness(mailbox) as harness:
            searched = await harness.invoke("mail.search")
            read = await harness.invoke("mail.read", {"id": 9})
            with Harness(FakeMailbox(refuse="login")) as refusing_login:
                refused = await refusing_login.invoke("mail.search")
            with Harness(FakeMailbox(refuse="connect")) as unreachable_server:
                unreachable = await unreachable_server.invoke("mail.search")
        self.assertEqual(set(mailbox.passwords), {PASSWORD})
        carried = [json.dumps(decision.data, ensure_ascii=False)
                   for decision in (searched, read, refused, unreachable)]
        for payload in carried:
            self.assertNotIn(PASSWORD, payload)
            self.assertNotIn("password", payload.casefold())
        self.assertFalse([record.getMessage() for record in records
                          if PASSWORD in record.getMessage()])
        # The tool schema and the tool's own words carry no secret either.
        for tool in harness.registry.describe():
            self.assertNotIn(PASSWORD, json.dumps(tool))

    async def test_the_password_is_only_handed_to_the_login_call(self):
        mailbox = FakeMailbox()
        with Harness(mailbox) as harness:
            await harness.invoke("mail.search")
        for call in mailbox.calls:
            self.assertNotIn(PASSWORD, str(call))
        self.assertEqual(mailbox.passwords, [PASSWORD])


class ArgumentTests(unittest.IsolatedAsyncioTestCase):
    def test_a_search_may_name_anything_or_nothing(self):
        empty = SearchArguments()
        self.assertEqual((empty.sender, empty.subject, empty.since, empty.unread, empty.limit),
                         (None, None, None, False, 20))
        named = SearchArguments.model_validate({"from": "bank", "since": "2026-12-01T08:00:00", "limit": 5})
        self.assertEqual((named.sender, named.since, named.limit), ("bank", "2026-12-01", 5))

    def test_unusable_arguments_are_refused_before_a_connection_is_made(self):
        for arguments in (
            {"since": "yesterday"},
            {"since": "2026-13-01"},
            {"limit": 0},
            {"limit": 51},
            {"unread": "yes"},
            {"sender": "bank"},
            {"from": ""},
            {"from": "x" * 201},
            {"before": "soon"},
            {"offset": -1},
            {"text": ""},
            {"cc": "bob"},
        ):
            with self.assertRaises(ValidationError, msg=arguments):
                SearchArguments.model_validate(arguments)
        for arguments in ({"id": 0}, {"id": "nine"}, {}, {"id": 1, "offset": -1},
                          {"id": 1, "folder": ""}, {"id": 1, "flag": "seen"}):
            with self.assertRaises(ValidationError, msg=arguments):
                ReadArguments.model_validate(arguments)

    async def test_bad_arguments_reach_no_mailbox(self):
        mailbox = FakeMailbox()
        with Harness(mailbox) as harness:
            denied = await harness.invoke("mail.read", {"id": 0})
        self.assertEqual((denied.status, denied.reason), ("denied", "invalid_arguments"))
        self.assertEqual(mailbox.calls, [])


class GroupTests(unittest.IsolatedAsyncioTestCase):
    def test_the_group_is_read_only_adult_only_and_aimed_at_no_target(self):
        carried = {tool.id: (tool.access, tool.roles, tool.target_field, tool.target_source, tool.keywords)
                   for tool in Harness().registry.tools.values()}
        self.assertEqual(carried, {
            "mail.search": ("read", frozenset({"adult"}), None, "argument", KEYWORDS),
            "mail.read": ("read", frozenset({"adult"}), None, "argument", KEYWORDS),
        })
        self.assertTrue({"mail", "email", "inbox", "anything from"} <= set(KEYWORDS))

    async def test_a_child_is_never_offered_mail(self):
        with Harness() as harness:
            denied = await harness.invoke("mail.search", context=adult("child"))
        self.assertEqual((denied.status, denied.reason), ("denied", "role_forbidden"))


class PipelineWiringTests(unittest.TestCase):
    """The group joins an adult's tools and answers to the mail words."""

    def state(self) -> SimpleNamespace:
        return SimpleNamespace(
            router=Router(Catalog()), db=None, bridge=BridgeCache(), configured_tools=[],
            client=None, approvals=Approvals(b"fixture-key"),
            settings=Settings(api_key="fixture",
                              primary=Backend(url="http://model.test/v1", model="fixture")),
        )

    def speaker(self, trust: str = "verified", kind: str | None = "adult", key: str | None = "resident"):
        turn = Turn(text="any mail from the bank", user_id="ha-user-1")
        turn._principal = Principal(key, trust, "ha_user" if key else "none", kind=kind)
        return turn

    def test_an_adult_speaker_is_offered_the_mail_tools(self):
        registry = pipeline.turn_registry(self.state(), self.speaker())
        self.assertTrue({"mail.search", "mail.read"} <= registry.tools.keys())

    def test_a_child_and_a_household_nobody_are_offered_none(self):
        for turn in (self.speaker(kind="child", key="kid"),
                     self.speaker(trust="household", key=None)):
            registry = pipeline.turn_registry(self.state(), turn)
            self.assertNotIn("mail.search", registry.tools)

    def test_a_recognized_adult_is_offered_their_own_mail(self):
        registry = pipeline.turn_registry(
            self.state(), self.speaker(trust="recognized", kind="adult", key="resident"))
        self.assertIn("mail.search", registry.tools)

    def test_the_mail_words_keep_the_group_for_a_spoken_request(self):
        registry = pipeline.turn_registry(self.state(), self.speaker())
        for phrase in ("read my mail", "check my email", "anything in my inbox",
                       "did I get a message from the bank", "anything from Bob today",
                       "did Bob email me", "did Bob mail me", "has Lisa emailed me",
                       "what's in the inbox", "any e-mail from the school"):
            kept = {tool.id for tool in pipeline.matching_tools(registry.tools.values(), phrase)}
            self.assertIn("mail.search", kept, phrase)
        kept = {tool.id for tool in pipeline.matching_tools(registry.tools.values(),
                                                            "turn off the kitchen light")}
        self.assertNotIn("mail.search", kept)

    def test_a_mail_turn_gets_the_time_a_slow_server_needs(self):
        runtime = pipeline.runtime_for(self.state(), self.speaker(), request_text="any mail from the bank")
        # The house reads come with every turn that has no bridge, mail words or not.
        self.assertEqual(set(runtime.registry.tools),
                         {"mail.search", "mail.read", "ha.state", "ha.find", "ha.history"})
        self.assertEqual(runtime.executor.deadline, 30)


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class AccountResolutionTests(unittest.IsolatedAsyncioTestCase):
    """The mailbox a turn reads is the person's own account, and never another's."""

    async def asyncSetUp(self):
        self.owner = f"mail-fixture-{uuid4()}"
        self.other = f"mail-fixture-{uuid4()}"
        self.box = SecretBox(Fernet.generate_key().decode())
        self.engine = create_async_engine(database_url())
        self.accounts = AccountStore(self.engine, self.box)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            for key in (self.owner, self.other):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Mail fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                {"keys": [self.owner, self.other]})

    async def connect(self, person_key: str, secret: str | None = PASSWORD, *, label: str = "Mail",
                      **config):
        return await self.accounts.create(NewAccount(
            person_key=person_key, kind="imap", label=label,
            config={"host": HOST, "username": USER, **config}, secret=secret,
        ))

    async def test_the_persons_account_is_found_with_its_secret_decrypted(self):
        await self.connect(self.owner)
        self.assertEqual(await mail.account_for(self.engine, self.box, self.owner), ACCOUNT)
        opener = mail.mail_for(self.engine, self.box, self.owner)
        self.assertEqual((await opener()).account, ACCOUNT)

    async def test_the_saved_port_tls_setting_and_folder_are_read_back(self):
        await self.connect(self.owner, port=143, ssl=False, folder="Arkiv")
        self.assertEqual(await mail.account_for(self.engine, self.box, self.owner),
                         mail.MailAccount(HOST, 143, False, USER, "Arkiv", PASSWORD))

    async def test_another_persons_mailbox_is_never_used(self):
        await self.connect(self.other)
        with self.assertRaises(mail.NoMailbox) as raised:
            await mail.account_for(self.engine, self.box, self.owner)
        self.assertEqual(str(raised.exception), mail.MISSING)
        self.assertIsNone(await mail.mail_for(self.engine, self.box, self.owner)())

    async def test_an_account_without_a_password_or_switched_off_says_connect_one(self):
        bare = await self.connect(self.owner, None, label="No password")
        with self.assertRaises(LookupError) as raised:
            await mail.account_for(self.engine, self.box, self.owner)
        self.assertEqual(str(raised.exception), mail.MISSING)
        await self.accounts.update(bare.id, AccountChange(label="With password", secret=PASSWORD))
        self.assertEqual((await mail.account_for(self.engine, self.box, self.owner)).secret, PASSWORD)
        await self.accounts.update(bare.id, AccountChange(enabled=False))
        with self.assertRaises(LookupError) as raised:
            await mail.account_for(self.engine, self.box, self.owner)
        self.assertEqual(str(raised.exception), mail.MISSING)

    async def test_a_password_the_box_cannot_read_is_not_guessed_at(self):
        await self.connect(self.owner)
        for box in (SecretBox(Fernet.generate_key().decode()), None):
            with self.assertRaises(LookupError) as raised:
                await mail.account_for(self.engine, box, self.owner)
            self.assertEqual(str(raised.exception), mail.UNREADABLE)
            self.assertNotIsInstance(raised.exception, mail.NoMailbox)
            with self.assertRaises(LookupError) as raised:
                await mail.mail_for(self.engine, box, self.owner)()
            self.assertEqual(str(raised.exception), mail.UNREADABLE)

    async def test_a_calendar_account_is_not_a_mailbox(self):
        await self.accounts.create(NewAccount(
            person_key=self.owner, kind="caldav", label="Calendar",
            config={"url": "https://cloud.example/dav", "username": USER}, secret=PASSWORD,
        ))
        with self.assertRaises(LookupError) as raised:
            await mail.account_for(self.engine, self.box, self.owner)
        self.assertEqual(str(raised.exception), mail.MISSING)

    async def test_the_tools_read_the_persons_account_through_the_box(self):
        await self.connect(self.owner)
        mailbox = FakeMailbox()
        registry = Registry(mail_tools(mail.mail_for(self.engine, self.box, self.owner)))
        executor = Executor(registry, MemoryLedger(), Approvals(b"fixture-key"))
        with fake_imap(mailbox):
            decision = await executor.invoke("mail.search", {}, adult(), Budget())
        self.assertEqual(decision.data["messages"][0]["subject"], "Din ordre ær på vej")
        self.assertEqual(mailbox.passwords, [PASSWORD])
        self.assertEqual(mailbox.calls[1], ("login", USER))

    async def test_a_person_with_no_account_is_told_to_connect_one(self):
        registry = Registry(mail_tools(mail.mail_for(self.engine, self.box, self.owner)))
        executor = Executor(registry, MemoryLedger(), Approvals(b"fixture-key"))
        decision = await executor.invoke("mail.read", {"id": 9}, adult(), Budget())
        self.assertEqual(decision.data, {"outcome": "mail_unavailable", "message": mail.MISSING})


ATTACHED = (
    "Date: Mon, 7 Dec 2026 10:00:00 +0100\r\n"
    "From: Bob <bob@example.dk>\r\n"
    "To: me@example.dk\r\n"
    "Subject: Din faktura\r\n"
    "Message-ID: <attached-6@example.dk>\r\n"
    "MIME-Version: 1.0\r\n"
    "Content-Type: multipart/mixed; boundary=fixture\r\n"
    "\r\n"
    "--fixture\r\n"
    "Content-Type: text/plain; charset=utf-8\r\n"
    "\r\n"
    "Fakturaen ligger ved.\r\n"
    "--fixture\r\n"
    "Content-Type: application/pdf; name=faktura.pdf\r\n"
    "Content-Transfer-Encoding: base64\r\n"
    "Content-Disposition: attachment; filename=faktura.pdf\r\n"
    "\r\n"
    "JVBERi0xLjQK\r\n"
    "--fixture\r\n"
    "Content-Type: image/png\r\n"
    "Content-Disposition: attachment; filename*=utf-8''kvittering%20%C3%A6.png\r\n"
    "\r\n"
    "PNG-FIXTURE\r\n"
    "--fixture--\r\n"
)


class CriteriaTests(unittest.IsolatedAsyncioTestCase):
    """The words, recipient, day span and paging a search may name."""

    async def test_text_to_and_before_reach_the_server_in_order(self):
        with Harness() as harness:
            await harness.invoke("mail.search", {
                "from": "bob", "to": "me@example.dk", "subject": "faktura", "text": "beløb 1.234",
                "since": "2026-11-01", "before": "2026-12-08",
            })
        self.assertEqual(harness.mailbox.searches, [(
            "FROM", '"bob"', "TO", '"me@example.dk"', "SUBJECT", '"faktura"',
            "TEXT", '"beløb 1.234"', "SINCE", "01-Nov-2026", "BEFORE", "08-Dec-2026",
        )])

    async def test_a_word_search_without_a_first_day_looks_at_sixty_days(self):
        with Harness() as harness:
            plain = await harness.invoke("mail.search", {"text": "kaffe"})
            earlier = await harness.invoke("mail.search", {"to": "bob", "before": "2026-06-01"})
        today = date.today()
        self.assertEqual(plain.data["searched_since"], (today - timedelta(days=60)).isoformat())
        self.assertEqual(earlier.data["searched_since"], "2026-04-02")
        self.assertIn("before 2026-06-01", earlier.data["note"])
        self.assertEqual(harness.mailbox.searches[1],
                         ("TO", '"bob"', "SINCE", "02-Apr-2026", "BEFORE", "01-Jun-2026"))

    async def test_turn_280_a_count_is_one_search_and_no_fetch(self):
        mailbox = FakeMailbox({uid: f"Subject: Faktura {uid}\r\n\r\nHej\r\n" for uid in range(1, 26)})
        with Harness(mailbox) as harness:
            counted = await harness.invoke("mail.search", {"subject": "faktura", "since": "2025-01-01",
                                                           "before": "2026-01-01", "count_only": True})
        self.assertEqual(counted.data, {"total": 25, "since": "2025-01-01", "before": "2026-01-01"})
        self.assertEqual(harness.mailbox.fetched, [])

    async def test_a_count_without_a_first_day_counts_the_whole_mailbox(self):
        with Harness() as harness:
            counted = await harness.invoke("mail.search", {"text": "faktura", "count_only": True})
        self.assertNotIn("since", counted.data)
        self.assertEqual(harness.mailbox.searches, [("TEXT", '"faktura"')])

    async def test_an_empty_search_asks_for_all(self):
        with Harness() as harness:
            await harness.invoke("mail.search")
        self.assertEqual(harness.mailbox.searches, [("ALL",)])

    async def test_offset_pages_through_the_matches_newest_first(self):
        mailbox = FakeMailbox({uid: f"Subject: Nummer {uid}\r\n\r\nHej\r\n" for uid in range(1, 26)})
        with Harness(mailbox) as harness:
            first = await harness.invoke("mail.search", {"limit": 10})
            second = await harness.invoke("mail.search", {"limit": 10, "offset": 10})
            last = await harness.invoke("mail.search", {"limit": 10, "offset": 20})
            beyond = await harness.invoke("mail.search", {"limit": 10, "offset": 40})
        self.assertEqual([m["uid"] for m in first.data["messages"]], list(range(25, 15, -1)))
        self.assertEqual((first.data["total"], first.data["next_offset"]), (25, 10))
        self.assertEqual([m["uid"] for m in second.data["messages"]], list(range(15, 5, -1)))
        self.assertEqual(second.data["next_offset"], 20)
        self.assertEqual([m["uid"] for m in last.data["messages"]], [5, 4, 3, 2, 1])
        self.assertEqual(last.data["total"], 25)
        self.assertNotIn("next_offset", last.data)
        self.assertEqual((beyond.data["count"], beyond.data["total"]), (0, 25))
        # Each page is one batched FETCH of exactly its own uids; a page with none fetches nothing.
        self.assertEqual([uids for uids, _ in mailbox.fetched],
                         [tuple(range(25, 15, -1)), tuple(range(15, 5, -1)), (5, 4, 3, 2, 1)])


class BatchedFetchTests(unittest.IsolatedAsyncioTestCase):
    """One FETCH for a page of headers, read whichever way the server lays it out."""

    async def test_every_hit_comes_from_one_fetch_with_flags_and_attachments(self):
        mailbox = FakeMailbox({**MESSAGES, 6: ATTACHED}, answered=[4, 6, 7, 9], unseen={4, 6})
        with Harness(mailbox) as harness:
            messages = (await harness.invoke("mail.search")).data["messages"]
        self.assertEqual(len(mailbox.fetched), 1)
        self.assertEqual([(m["uid"], m["unread"], m["has_attachments"]) for m in messages],
                         [(9, False, False),
                          (7, False, False), (6, True, True), (4, True, False)])
        self.assertEqual(messages[2]["message_id"], "<attached-6@example.dk>")
        self.assertEqual(messages[2]["from"], "Bob <bob@example.dk>")

    async def test_a_message_gone_between_search_and_fetch_is_left_out(self):
        mailbox = FakeMailbox(answered=[4, 5, 7, 9])
        with Harness(mailbox) as harness:
            messages = (await harness.invoke("mail.search")).data["messages"]
        self.assertEqual([m["uid"] for m in messages], [9, 7, 4])
        self.assertEqual(mailbox.fetched, [((9, 7, 5, 4), mail.FETCH_HEADERS)])

    def test_records_are_split_whether_metadata_leads_or_trails_the_literal(self):
        data = [
            (b"1 (UID 12 FLAGS (\\Seen) BODY[HEADER.FIELDS (DATE FROM TO SUBJECT MESSAGE-ID)] {18}",
             b"Subject: Tolv\r\n\r\n"),
            b" BODYSTRUCTURE (\"TEXT\" \"PLAIN\" NIL NIL NIL \"7BIT\" 4 1 NIL NIL NIL))",
            (b"2 (UID 11 BODYSTRUCTURE ((\"TEXT\" \"PLAIN\" NIL NIL NIL \"7BIT\" 4 1 NIL NIL NIL)"
             b"(\"APPLICATION\" \"PDF\" (\"NAME\" {5}", b"a.pdf"),
            (b") NIL NIL \"BASE64\" 9 NIL NIL NIL) \"MIXED\") FLAGS () "
             b"BODY[HEADER.FIELDS (DATE FROM TO SUBJECT MESSAGE-ID)] {19}", b"Subject: Elleve\r\n\r\n"),
            b")",
        ]
        client = SimpleNamespace(uid=lambda *arguments: ("OK", data))
        rows = mail.headers_of(client, [12, 11])
        self.assertEqual([(r["uid"], r["subject"], r["unread"], r["has_attachments"]) for r in rows],
                         [(12, "Tolv", False, False), (11, "Elleve", True, True)])

    async def test_no_hits_means_no_fetch(self):
        with Harness(FakeMailbox(answered=[])) as harness:
            await harness.invoke("mail.search", {"since": "2026-01-01"})
        self.assertEqual(harness.mailbox.fetched, [])


class FolderTests(unittest.IsolatedAsyncioTestCase):
    """Another folder is opened only once the server's LIST names it."""

    async def test_the_account_folder_needs_no_list(self):
        with Harness() as harness:
            await harness.invoke("mail.search")
        self.assertNotIn(("list",), harness.mailbox.calls)
        self.assertEqual(harness.mailbox.selected, ["INBOX"])

    async def test_a_listed_folder_is_opened_read_only_by_its_server_name(self):
        for asked, selected in (("Sent Items", '"Sent Items"'), ("sent items", '"Sent Items"'),
                                ("Archive", "Archive"), ("Sendt ældre", '"Sendt &AOY-ldre"'),
                                ("inbox", "INBOX")):
            with Harness() as harness:
                decision = await harness.invoke("mail.search", {"folder": asked})
            self.assertEqual(decision.status, "read", asked)
            self.assertEqual(decision.data["folder"], asked)
            self.assertIn(("select", selected, True), harness.mailbox.calls, asked)

    async def test_an_unknown_or_unselectable_folder_is_refused_with_the_known_ones(self):
        for asked in ("Spam", "[Gmail]"):
            with Harness() as harness:
                decision = await harness.invoke("mail.search", {"folder": asked})
            self.assertEqual(decision.data["outcome"], "mail_unavailable")
            self.assertIn(f"no folder named {asked}", decision.data["message"])
            self.assertIn("Sent Items", decision.data["message"])
            self.assertIn("Sendt ældre", decision.data["message"])
            self.assertEqual(harness.mailbox.selected, [])
            self.assertFalse([call for call in harness.mailbox.calls if call[0] == "uid"])

    async def test_a_read_opens_the_folder_its_search_named(self):
        with Harness() as harness:
            decision = await harness.invoke("mail.read", {"id": 9, "folder": "Archive"})
        self.assertEqual(decision.status, "read")
        self.assertEqual(harness.mailbox.selected, ["Archive"])

    async def test_a_mail_watch_reads_its_own_folder_only(self):
        mailbox = FakeMailbox()
        registry = Registry(mail_tools(returning(mail.MailClient(ACCOUNT)), after_uid=5))
        executor = Executor(registry, MemoryLedger(), Approvals(b"fixture-key"))
        with fake_imap(mailbox):
            searched = await executor.invoke("mail.search", {"folder": "Archive"}, adult(), Budget())
            read = await executor.invoke("mail.read", {"id": 9, "folder": "Archive"}, adult(), Budget())
        self.assertEqual(searched.data["outcome"], "folder_not_watched")
        self.assertEqual(read.data["outcome"], "folder_not_watched")
        self.assertEqual(mailbox.calls, [])

    def test_list_answers_are_read_in_every_shape(self):
        names = mail.folder_names([
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren) "." Drafts',
            b'(\\Noselect) "/" "[Gmail]"',
            (b'(\\HasNoChildren) "/" {10}', b"Odd \"name\""),
            b'(\\HasNoChildren) NIL "Quoted \\"inner\\""',
            b"",
        ])
        self.assertEqual(names, ["INBOX", "Drafts", 'Odd "name"', 'Quoted "inner"'])
        self.assertEqual(mail.utf7_decoded("Sendt &AOY-ldre &- Co"), "Sendt ældre & Co")
        self.assertEqual(mail.mailbox_name("INBOX"), "INBOX")
        self.assertEqual(mail.mailbox_name('a "b"'), '"a \\"b\\""')


class AttachmentAndPagingTests(unittest.IsolatedAsyncioTestCase):
    """A read names a message's files and pages a long text, never reading a file out."""

    async def test_attachments_are_listed_by_name_size_and_type(self):
        with Harness(FakeMailbox({6: ATTACHED})) as harness:
            decision = await harness.invoke("mail.read", {"id": 6})
        self.assertEqual(decision.data["text"], "Fakturaen ligger ved.")
        self.assertEqual(decision.data["attachments"], [
            {"filename": "faktura.pdf", "size": 9, "type": "application/pdf"},
            {"filename": "kvittering æ.png", "size": len(b"PNG-FIXTURE"), "type": "image/png"},
        ])
        self.assertNotIn("PNG-FIXTURE", json.dumps(decision.data))
        self.assertNotIn("JVBERi", json.dumps(decision.data))

    async def test_a_long_text_is_read_page_by_page_without_a_gap(self):
        body = "".join(f"Linje {n} med æøå.\n" for n in range(600))
        mailbox = FakeMailbox({5: f"Subject: Langt\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{body}"},
                              unseen=set())
        pages: list[str] = []
        offset = 0
        with Harness(mailbox) as harness:
            while True:
                decision = await harness.invoke("mail.read", {"id": 5, "offset": offset})
                data = decision.data
                self.assertLessEqual(len(data["text"].encode()), mail.MAX_TEXT)
                pages.append(data["text"])
                if "next_offset" not in data:
                    self.assertFalse(data["truncated"])
                    break
                self.assertTrue(data["truncated"])
                self.assertEqual(data["length"], len(mail.cleaned(body).encode()))
                offset = data["next_offset"]
        self.assertGreater(len(pages), 2)
        self.assertEqual("".join(pages), mail.cleaned(body))

    async def test_an_offset_past_the_end_reads_nothing(self):
        mailbox = FakeMailbox({5: "Subject: Kort\r\n\r\nHej\r\n"}, unseen=set())
        with Harness(mailbox) as harness:
            decision = await harness.invoke("mail.read", {"id": 5, "offset": 500})
        self.assertEqual((decision.data["text"], decision.data["truncated"]), ("", False))

    def test_a_window_never_splits_a_letter(self):
        text = "æ" * 3000
        first, following = mail.window(text, 0)
        self.assertEqual((first, following), ("æ" * 2048, 4096))
        rest, more = mail.window(text, following)
        self.assertEqual((rest, more), ("æ" * 952, None))
        # An offset in the middle of a letter moves forward to the next whole one.
        self.assertEqual(mail.window("æb", 1), ("b", None))


class EncodingTests(unittest.TestCase):
    """The small readers the tools lean on, without a server in the way."""

    def test_a_date_is_written_the_way_an_imap_since_reads_it(self):
        self.assertEqual(mail.imap_date(date(2026, 1, 5)), "05-Jan-2026")
        self.assertEqual(mail.imap_date(date(2026, 12, 31)), "31-Dec-2026")

    def test_an_html_body_loses_its_markup_and_keeps_its_letters(self):
        self.assertEqual(mail.html_to_text("<p>Kaffe &amp; te</p><p>Tak</p>"),
                         "\nKaffe & te\n\nTak\n")
        self.assertEqual(mail.cleaned("  Hej  \r\n\r\n\r\n\r\nDer  \r\n"), "Hej\n\nDer")

    def test_an_over_long_text_is_cut_on_a_character_boundary(self):
        text, shortened = mail.clip("æ" * 3000)
        self.assertTrue(shortened)
        self.assertLessEqual(len(text.encode()), mail.MAX_TEXT)
        self.assertEqual(text, "æ" * 2048)
        self.assertEqual(mail.clip("Hej"), ("Hej", False))

    def test_an_unknown_charset_falls_back_instead_of_failing(self):
        part = SimpleNamespace(
            get_payload=lambda decode=False: b"Kaffe",
            get_content_charset=lambda: "x-unknown-charset",
        )
        self.assertEqual(mail.part_text(part), "Kaffe")


class RecordingClient:
    """An IMAP client that answers LIST and APPEND only and records every command it is sent.

    Any other attribute is a command the code had no business sending (CREATE, SELECT, UID
    STORE, EXPUNGE, …): it is recorded and fails the test on the spot.
    """

    def __init__(self, folders=None, *, status: str = "OK") -> None:
        self.folders = list(folders or [])
        self.status = status
        self.calls: list[tuple] = []

    def list(self, directory='""', pattern="*"):
        self.calls.append(("list",))
        return self.status, list(self.folders)

    def append(self, folder, flags, date_time, message):
        self.calls.append(("append", folder, flags, date_time, message))
        return self.status, [b"APPEND completed"]

    def __getattr__(self, name):
        self.calls.append(("unexpected", name))
        raise AssertionError(f"unexpected IMAP command {name}")


SENT_RAW = b"From: me@example.dk\r\nTo: shop@example.dk\r\nSubject: Re: ordre\r\n\r\nTak.\r\n"
SENT_WHEN = datetime(2026, 12, 20, 9, 30, tzinfo=UTC)


class ListFoldersTests(unittest.IsolatedAsyncioTestCase):
    """The folder list names each folder's SPECIAL-USE kind and sends only LIST (MC-04)."""

    def test_special_use_names_the_kind_and_the_usual_names_fill_the_rest(self):
        client = RecordingClient(FakeMailbox().folders)
        folders = mail.list_folders(client)
        self.assertEqual(folders, [
            mail.FolderInfo("INBOX", "INBOX", "inbox"),
            mail.FolderInfo("Sent Items", "Sent Items", "sent"),
            mail.FolderInfo("Archive", "Archive", "archive"),
            mail.FolderInfo("Sendt &AOY-ldre", "Sendt ældre", None),
        ])
        self.assertEqual(client.calls, [("list",)])

    def test_a_special_use_flag_wins_over_a_usual_name(self):
        client = RecordingClient([
            b'(\\HasNoChildren) "/" Inbox',
            b'(\\HasNoChildren) "/" Sent',
            b'(\\HasNoChildren \\Sent) "/" "Sendte elementer"',
            b'(\\Drafts) "/" Kladder',
            b'(\\Trash) "/" Papirkurv',
            b'(\\Junk) "/" "U&APg-nsket"',
            b'(\\Archive) "/" Arkiv',
            b'(\\All) "/" "Alle mails"',
            b'(\\Sent) "/" "Second sent"',
            b'(\\HasNoChildren) "/" Trash',
        ])
        kinds = {folder.display: folder.special for folder in mail.list_folders(client)}
        self.assertEqual(kinds, {
            "Inbox": "inbox", "Sent": None, "Sendte elementer": "sent", "Kladder": "drafts",
            "Papirkurv": "trash", "Uønsket": "junk", "Arkiv": "archive", "Alle mails": None,
            "Second sent": None, "Trash": None,
        })

    def test_without_special_use_the_usual_names_are_read_in_order(self):
        client = RecordingClient([
            b'(\\HasNoChildren) "." INBOX',
            b'(\\HasNoChildren) "." "INBOX.Sent Messages"',
            b'(\\HasNoChildren) "." INBOX.Sent',
            b'(\\HasNoChildren) "." INBOX.Drafts',
            b'(\\HasNoChildren) "." "deleted items"',
            b'(\\HasNoChildren) "." Spam',
            b'(\\HasNoChildren) "." Archives',
        ])
        kinds = {folder.name: folder.special for folder in mail.list_folders(client)}
        self.assertEqual(kinds, {
            "INBOX": "inbox", "INBOX.Sent Messages": None, "INBOX.Sent": "sent",
            "INBOX.Drafts": "drafts", "deleted items": "trash", "Spam": "junk", "Archives": "archive",
        })

    def test_unselectable_folders_are_left_out_and_literal_names_kept(self):
        client = RecordingClient([
            b'(\\Noselect \\HasChildren) "/" "[Gmail]"',
            b'(\\NonExistent \\Sent) "/" Sent',
            (b'(\\HasNoChildren \\Sent) "/" {12}', b"Sent \"mail\""),
            b'(\\HasNoChildren) "/" "Mit arkiv"',
        ])
        self.assertEqual(mail.list_folders(client), [
            mail.FolderInfo('Sent "mail"', 'Sent "mail"', "sent"),
            mail.FolderInfo("Mit arkiv", "Mit arkiv", None),
        ])
        self.assertEqual(mail.mailbox_name("Mit arkiv"), '"Mit arkiv"')

    def test_a_refused_list_is_said_in_words(self):
        with self.assertRaisesRegex(LookupError, "could not list the folders"):
            mail.list_folders(RecordingClient(status="NO"))

    async def test_the_client_lists_folders_over_a_read_only_connection(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            folders = await mail.MailClient(ACCOUNT).folders()
        self.assertEqual([folder.special for folder in folders], ["inbox", "sent", "archive", None])
        self.assertEqual([call[0] for call in mailbox.calls], ["connect", "login", "select", "list", "logout"])
        self.assertIn(("select", "INBOX", True), mailbox.calls)
        self.assertEqual(mailbox.passwords, [PASSWORD])


class SentFolderTests(unittest.TestCase):
    """03 §3.5: the setting, else SPECIAL-USE \\Sent, else the usual names; never CREATE."""

    def test_the_setting_wins_and_is_spelled_as_the_server_lists_it(self):
        folders = FakeMailbox().folders
        for configured, expected in (("Sendt ældre", "Sendt &AOY-ldre"), ("sendt ÆLDRE", "Sendt &AOY-ldre"),
                                     (" Archive ", "Archive"), ("Sendt &AOY-ldre", "Sendt &AOY-ldre")):
            client = RecordingClient(folders)
            self.assertEqual(mail.sent_folder(client, configured), expected, configured)
            self.assertEqual(client.calls, [("list",)])

    def test_a_setting_the_server_does_not_list_saves_nowhere(self):
        for folders in (FakeMailbox().folders, [b'(\\Noselect) "/" Udbakke', b'(\\Sent) "/" Sent']):
            client = RecordingClient(folders)
            self.assertIsNone(mail.sent_folder(client, "Udbakke"))
            self.assertEqual(client.calls, [("list",)])

    def test_without_a_setting_special_use_comes_first(self):
        for configured in (None, "", "  "):
            client = RecordingClient([b'(\\HasNoChildren) "/" Sent', b'(\\Sent) "/" "Sendte elementer"'])
            self.assertEqual(mail.sent_folder(client, configured), "Sendte elementer")

    def test_then_the_first_usual_name_that_exists(self):
        cases = (
            ([b'() "/" "Sent Messages"', b'() "/" "Sent Items"', b'() "." INBOX.Sent'], "INBOX.Sent"),
            ([b'() "/" "Sent Messages"', b'() "/" "Sent Items"'], "Sent Items"),
            ([b'() "/" "sent messages"'], "sent messages"),
            ([b'() "/" "Sent Messages"', b'() "/" Sent'], "Sent"),
            ([b'(\\Noselect) "/" Sent', b'() "/" "Sent Messages"'], "Sent Messages"),
        )
        for folders, expected in cases:
            self.assertEqual(mail.sent_folder(RecordingClient(folders), None), expected, folders)

    def test_no_sent_folder_answers_none_and_creates_nothing(self):
        client = RecordingClient([b'() "/" INBOX', b'() "/" Archive', b'() "/" "Sendt post"'])
        self.assertIsNone(mail.sent_folder(client, None))
        self.assertEqual(client.calls, [("list",)])


class UnreadOnly(FakeMailbox):
    """A fixture server whose SEARCH honours UNSEEN, so the unread filter can be read off the answer."""

    def search_answer(self, *criteria: str) -> bytes:
        found = [uid for uid in self.answered if "UNSEEN" not in criteria or uid in self.unseen]
        return " ".join(str(uid) for uid in found).encode()


class ListMessagesTests(unittest.IsolatedAsyncioTestCase):
    """One page of a folder, newest first, read with PEEK, with a next_offset (MC-04)."""

    async def test_a_page_is_newest_first_with_the_sender_split(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            page = await mail.MailClient(ACCOUNT).messages()
        self.assertEqual([message["uid"] for message in page["messages"]], [9, 7, 4])
        self.assertEqual(page["messages"][0], {
            "uid": 9, "folder": "INBOX", "date": "Wed, 09 Dec 2026 08:15:00 +0100",
            "from_name": "Købmand", "from_addr": "shop@example.dk", "to": "me@example.dk",
            "subject": "Din ordre ær på vej", "unread": True, "has_attachments": False,
        })
        self.assertEqual(page["messages"][1]["from_name"], "")
        self.assertEqual(page["messages"][1]["from_addr"], "bank@example.dk")
        self.assertFalse(page["messages"][1]["unread"])
        self.assertEqual((page["next_offset"], page["total"], page["uidvalidity"]), (None, 3, 8))
        self.assertEqual(mailbox.searches, [("ALL",)])
        self.assertEqual(mailbox.selected, ["INBOX"])
        self.assertIn(("select", "INBOX", True), mailbox.calls)
        self.assertEqual(mailbox.stores, [])
        self.assertTrue(all("BODY.PEEK[" in item for _, item in mailbox.fetched))

    async def test_pages_follow_next_offset_to_the_end(self):
        mailbox = FakeMailbox()
        seen: list[int] = []
        offset: int | None = 0
        pages = 0
        with fake_imap(mailbox):
            while offset is not None:
                page = await mail.MailClient(ACCOUNT).messages(offset=offset, limit=2)
                seen.extend(message["uid"] for message in page["messages"])
                offset = page["next_offset"]
                pages += 1
        self.assertEqual((seen, pages), ([9, 7, 4], 2))
        self.assertEqual(mailbox.fetched, [((9, 7), mail.FETCH_HEADERS), (4, mail.FETCH_HEADERS)])

    def test_offset_and_limit_are_held_to_sane_values(self):
        mailbox = FakeMailbox({uid: PLAIN for uid in range(1, 61)})
        client = mailbox.server(secure=True)(HOST)
        first = mail.list_messages(client, "INBOX", -5, 500)
        self.assertEqual((len(first["messages"]), first["messages"][0]["uid"], first["next_offset"]), (50, 60, 50))
        last = mail.list_messages(client, "INBOX", 50, 50)
        self.assertEqual(([m["uid"] for m in last["messages"]], last["next_offset"]), (list(range(10, 0, -1)), None))
        self.assertEqual(mail.list_messages(client, "INBOX", True, 0)["messages"][0]["uid"], 60)
        beyond = mail.list_messages(client, "INBOX", 100, 10)
        self.assertEqual((beyond["messages"], beyond["next_offset"], beyond["total"]), ([], None, 60))

    async def test_the_unread_filter_asks_for_unseen_only(self):
        mailbox = UnreadOnly()
        with fake_imap(mailbox):
            page = await mail.MailClient(ACCOUNT).messages(unread=True)
        self.assertEqual(mailbox.searches, [("UNSEEN",)])
        self.assertEqual([message["uid"] for message in page["messages"]], [9, 4])
        self.assertTrue(all(message["unread"] for message in page["messages"]))
        self.assertEqual(mailbox.stores, [])

    async def test_a_query_searches_sender_subject_and_recipient_without_adding_keys(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            await mail.MailClient(ACCOUNT).messages(q='ordre" UNSEEN (\\', unread=True)
        words = '"ordre UNSEEN ("'
        self.assertEqual(mailbox.searches,
                         [("OR", "FROM", words, "OR", "SUBJECT", words, "TO", words, "UNSEEN")])
        self.assertEqual(mail.message_query("   "), [])

    async def test_another_folder_is_opened_read_only_and_labels_its_rows(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            page = await mail.MailClient(ACCOUNT).messages("Sent Items", limit=1)
        self.assertIn(("select", '"Sent Items"', True), mailbox.calls)
        self.assertEqual(page["messages"][0]["folder"], "Sent Items")
        self.assertEqual(page["next_offset"], 1)


class AppendSentTests(unittest.IsolatedAsyncioTestCase):
    """D6: append_sent sends exactly one APPEND with \\Seen and nothing else (MC-04)."""

    def test_exactly_one_append_with_seen_and_nothing_else(self):
        client = RecordingClient()
        self.assertIsNone(mail.append_sent(client, "Sent Items", SENT_RAW, SENT_WHEN))
        self.assertEqual(client.calls, [("append", '"Sent Items"', "(\\Seen)", SENT_WHEN, SENT_RAW)])
        client = RecordingClient()
        mail.append_sent(client, "INBOX.Sent", SENT_RAW)
        (call,) = client.calls
        self.assertEqual(call[:3], ("append", "INBOX.Sent", "(\\Seen)"))
        self.assertIsNotNone(call[3].tzinfo)
        self.assertEqual(call[4], SENT_RAW)

    def test_the_date_is_written_as_an_imap_internal_date(self):
        self.assertEqual(imaplib.Time2Internaldate(SENT_WHEN), '"20-Dec-2026 09:30:00 +0000"')

    def test_a_refused_append_is_said_in_words(self):
        with self.assertRaisesRegex(LookupError, "could not save the message to the Sent folder"):
            mail.append_sent(RecordingClient(status="NO"), "Sent", SENT_RAW, SENT_WHEN)

    def test_a_bad_folder_or_message_is_refused_before_anything_is_sent(self):
        for folder, raw in (("Sent\r\nA1 DELETE INBOX", SENT_RAW), ("", SENT_RAW), ("  ", SENT_RAW),
                            (None, SENT_RAW), ("Sent", b""), ("Sent", "text"), ("Sent", None)):
            client = RecordingClient()
            with self.assertRaises(ValueError):
                mail.append_sent(client, folder, raw, SENT_WHEN)
            self.assertEqual(client.calls, [], (folder, raw))

    async def test_saving_lists_then_appends_once_over_a_read_only_connection(self):
        mailbox = FakeMailbox()
        with fake_imap(mailbox):
            saved = await mail.MailClient(ACCOUNT).save_sent(SENT_RAW)
        self.assertEqual(saved, "Sent Items")
        self.assertEqual([call[0] for call in mailbox.calls],
                         ["connect", "login", "select", "list", "append", "logout"])
        self.assertIn(("select", "INBOX", True), mailbox.calls)
        appends = [call for call in mailbox.calls if call[0] == "append"]
        self.assertEqual(len(appends), 1)
        self.assertEqual(appends[0][1:3], ('"Sent Items"', "(\\Seen)"))
        self.assertEqual(appends[0][4], SENT_RAW)

    async def test_no_sent_folder_saves_nothing_and_a_refusal_is_reported(self):
        mailbox = FakeMailbox(folders=[b'() "/" INBOX', b'() "/" Archive'])
        with fake_imap(mailbox):
            self.assertIsNone(await mail.MailClient(ACCOUNT).save_sent(SENT_RAW))
        self.assertNotIn("append", [call[0] for call in mailbox.calls])
        mailbox = FakeMailbox(refuse="append")
        with fake_imap(mailbox), self.assertRaisesRegex(LookupError, "Sent folder"):
            await mail.MailClient(ACCOUNT).save_sent(SENT_RAW, "Archive")
        self.assertEqual([call[1] for call in mailbox.calls if call[0] == "append"], ["Archive"])

    def test_the_module_sends_no_other_imap_write(self):
        source = Path(mail.__file__).read_text(encoding="utf-8")
        # The person's own move/delete writes live in these three functions and nowhere else.
        writers = "".join(inspect.getsource(function) for function in (
            mail.move_message, mail.delete_message, mail._expunge_one))
        self.assertIn(writers.split("\n", 1)[0], source)
        rest = source
        for function in (mail.move_message, mail.delete_message, mail._expunge_one):
            rest = rest.replace(inspect.getsource(function), "")
        for command in ("create", "delete", "rename", "expunge", "copy", "move", "subscribe"):
            self.assertNotRegex(rest, rf"client\.{command}\(", command)
            self.assertNotRegex(rest, rf"\"{command.upper()}\"", command)
        for command in ("create", "rename", "subscribe"):
            self.assertNotRegex(writers, rf"client\.{command}\(", command)
        self.assertEqual(len(re.findall(r"client\.append\(", source)), 1)
        self.assertEqual(len(re.findall(r"\"STORE\"", rest)), 1)
