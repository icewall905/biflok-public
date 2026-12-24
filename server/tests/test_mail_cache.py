"""The local mail cache: store helpers, IMAP read helpers, sync worker and API routes.

Fakes only: ``test_mail``'s :class:`FakeMailbox` behind ``fake_imap`` for IMAP, and a small
fake client for the sync loop; no real mailbox, network or model is touched. The database
checks skip unless ``POSTGRES_DB=biflok_tool_test``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from datetime import UTC, date, datetime, timedelta, timezone
from email import message_from_bytes, policy
from email.utils import format_datetime, parsedate_to_datetime
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_mail import (
    ACCOUNT,
    HOST,
    INVOICE,
    NEWSLETTER,
    PASSWORD,
    PLAIN,
    USER,
    FakeMailbox,
    collected_logs,
    fake_imap,
)

from biflok import auth, mail
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.mailcache import store as cache_store
from biflok.mailcache import sync as cache_sync
from biflok.mailsend import api as mailsend_api
from biflok.mailsend.models import MailCacheSettings
from biflok.mailtriage import store as triage_store
from biflok.mailtriage.models import ProfileCreate
from biflok.settings_store import SecretBox

requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test",
    reason="requires the disposable test database",
)
BASE = "/admin/api/mail"
SYNC_PREFIX = "mailcache-sync-"
API_PREFIX = "mailcache-api-"
SECRET = "mailcache-app-password-never-leaks"
UIDVALIDITY = 880_123
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

SPOOF = (
    f"From: =?UTF-8?B?{base64.b64encode(b'evil@attacker.example').decode()}?=\r\n"
    "To: me@example.dk\r\n"
    "Subject: Spoof\r\n"
    "Message-ID: <spoof-13@example.com>\r\n"
    "\r\n"
    "Hi.\r\n"
)
ATTACHED = (
    "Date: Mon, 7 Dec 2026 10:00:00 +0100\r\n"
    "From: Bob <bob@example.dk>\r\n"
    "To: me@example.dk\r\n"
    "Subject: Din faktura\r\n"
    "Message-ID: <attached-16@example.dk>\r\n"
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
LONG_BODY = "word " * 25_000
LONG_MESSAGE = (
    "Date: Tue, 08 Dec 2026 09:00:00 +0100\r\n"
    "From: long@example.dk\r\n"
    "Subject: Long message\r\n"
    "Message-ID: <long-20@example.dk>\r\n"
    "\r\n"
    + LONG_BODY
    + "\r\n"
)
SEEN_MESSAGE = (
    "Date: Wed, 9 Dec 2026 08:15:00 +0100\r\n"
    "From: Shop <shop@example.dk>\r\n"
    "To: me@example.dk\r\n"
    "Subject: Seen toggle fixture\r\n"
    "Message-ID: <seen-15@example.dk>\r\n"
    "\r\n"
    "Toggle me.\r\n"
)


class CacheMailbox(FakeMailbox):
    """FakeMailbox whose SEARCH answers honour ``SINCE`` from each message's Date header."""

    def search_answer(self, *criteria: str) -> bytes:
        if len(criteria) >= 2 and criteria[0] == "SINCE":
            day, month_name, year = criteria[1].split("-")
            since = date(int(year), mail.MONTHS.index(month_name) + 1, int(day))
            found: list[int] = []
            for uid, raw in self.messages.items():
                try:
                    message = message_from_bytes(raw.encode("utf-8"), policy=policy.default)
                    value = message.get("Date")
                    if value is None:
                        continue
                    parsed = parsedate_to_datetime(str(value))
                    if parsed is None:
                        continue
                    when = parsed.astimezone(UTC).date() if parsed.tzinfo else parsed.date()
                    if when >= since:
                        found.append(uid)
                except (TypeError, ValueError, IndexError, OverflowError):
                    continue
            return " ".join(str(uid) for uid in sorted(found, reverse=True)).encode()
        return super().search_answer(*criteria)


def message_with_date(uid: int, when: date, *, subject: str | None = None,
                      body: str | None = None) -> str:
    stamp = format_datetime(datetime(when.year, when.month, when.day, 10, 0, tzinfo=UTC))
    return (
        f"Date: {stamp}\r\n"
        f"From: Sender {uid} <sender{uid}@example.dk>\r\n"
        "To: me@example.dk\r\n"
        f"Subject: {subject or f'Message {uid}'}\r\n"
        f"Message-ID: <cache-{uid}@example.dk>\r\n"
        "\r\n"
        f"{body or f'Body words for message {uid}.'}\r\n"
    )


def attachment_message_with_date(uid: int, when: date) -> str:
    stamp = format_datetime(datetime(when.year, when.month, when.day, 10, 0, tzinfo=UTC))
    return (
        f"Date: {stamp}\r\n"
        f"From: Sender {uid} <sender{uid}@example.dk>\r\n"
        "To: me@example.dk\r\n"
        f"Subject: Attachment {uid}\r\n"
        f"Message-ID: <attach-{uid}@example.dk>\r\n"
        "MIME-Version: 1.0\r\n"
        "Content-Type: multipart/mixed; boundary=b\r\n"
        "\r\n"
        "--b\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "\r\n"
        f"Message words {uid}.\r\n"
        "--b\r\n"
        'Content-Type: application/pdf; name="faktura.pdf"\r\n'
        'Content-Disposition: attachment; filename="faktura.pdf"\r\n'
        "Content-Transfer-Encoding: base64\r\n"
        "\r\n"
        "JVBERi0xLjQK\r\n"
        "--b--\r\n"
    )


# --- Unit helpers without a database ---------------------------------------------------------


def test_months_cutoff_clamps_month_ends_and_rolls_over_years():
    now = datetime(2026, 3, 31, 23, 30, tzinfo=UTC)
    assert cache_store.months_cutoff(now, 3) == datetime(2025, 12, 31, 23, 30, tzinfo=UTC)
    assert cache_store.months_cutoff(now, 6) == datetime(2025, 9, 30, 23, 30, tzinfo=UTC)
    assert cache_store.months_cutoff(now, 12) == datetime(2025, 3, 31, 23, 30, tzinfo=UTC)
    assert cache_store.months_cutoff(now, 24) == datetime(2024, 3, 31, 23, 30, tzinfo=UTC)
    assert cache_store.months_cutoff(
        datetime(2026, 5, 31, 8, 15, tzinfo=UTC), 3,
    ) == datetime(2026, 2, 28, 8, 15, tzinfo=UTC)
    assert cache_store.months_cutoff(
        datetime(2024, 8, 31, 8, 15, tzinfo=UTC), 6,
    ) == datetime(2024, 2, 29, 8, 15, tzinfo=UTC)
    assert cache_store.months_cutoff(
        datetime(2026, 1, 31, 8, 15, tzinfo=UTC), 3,
    ) == datetime(2025, 10, 31, 8, 15, tzinfo=UTC)
    zone = timezone(timedelta(hours=2))
    local = datetime(2026, 5, 31, 8, 15, tzinfo=zone)
    cut = cache_store.months_cutoff(local, 3)
    assert cut == datetime(2026, 2, 28, 8, 15, tzinfo=zone)
    assert cut.tzinfo is zone


@pytest.mark.parametrize("value", [3, 6, 12, 24])
def test_valid_months_accepts_the_choices(value):
    assert cache_store.valid_months(value) == value


@pytest.mark.parametrize("value", [True, False, 0, 1, 13, "12", "3", 12.0, None, [], {}])
def test_valid_months_rejects_bool_strings_and_unknown_values(value):
    assert cache_store.valid_months(value) == cache_store.DEFAULT_CACHE_MONTHS == 12
    assert cache_store.CACHE_MONTH_CHOICES == (3, 6, 12, 24)
    assert cache_store.PREFERENCE_KEY == "mail_cache_months"


def test_cache_settings_model_rejects_non_choices_and_coercion():
    assert MailCacheSettings(months=3).months == 3
    for bad in (0, 13, True, False, "3", 3.0, None):
        with pytest.raises(ValidationError):
            MailCacheSettings(months=bad)


# --- mail.py cache helpers through the real MailClient path ----------------------------------


def test_cache_uids_sends_search_since_and_returns_newest_first_uids():
    async def exercise():
        old = message_with_date(12, date(2019, 1, 1))
        mailbox = CacheMailbox(
            {4: NEWSLETTER, 7: INVOICE, 9: PLAIN, 12: old},
            unseen={4, 9}, uidvalidity=42,
        )
        with fake_imap(mailbox):
            result = await mail.MailClient(ACCOUNT).perform(
                lambda client: mail.cache_uids(client, date(2026, 12, 1)), mail.SEARCH_FAILED,
            )
        assert result == (42, [9, 7])
        assert mailbox.searches == [("SINCE", "01-Dec-2026")]
        assert mailbox.stores == []
        assert all(call[2] is True for call in mailbox.calls if call[0] == "select")
    asyncio.run(exercise())


def test_cache_uids_skips_a_folder_without_uidvalidity():
    class NoUidValidity:
        def __init__(self):
            self.uid_calls = []

        def response(self, code):
            return code, []

        def uid(self, *arguments):
            self.uid_calls.append(arguments)
            return "OK", [b"9 7"]

    session = NoUidValidity()
    assert mail.cache_uids(session, date(2026, 12, 1)) == (None, [])
    assert session.uid_calls == []


def test_cache_entries_reads_peek_only_and_never_stores_attachments():
    async def exercise():
        mailbox = CacheMailbox(
            {4: NEWSLETTER, 7: INVOICE, 9: PLAIN, 13: SPOOF, 16: ATTACHED, 20: LONG_MESSAGE},
            unseen={4, 9, 16}, uidvalidity=77,
        )
        with fake_imap(mailbox):
            entries = await mail.MailClient(ACCOUNT).perform(
                lambda client: mail.cache_entries(
                    client, [9, 7, 4, 16, 13, 20, 999]),
                mail.READ_FAILED,
            )
        assert mailbox.stores == []
        for call in mailbox.calls:
            if call[0] == "uid" and call[1] == "FETCH":
                assert call[3] == mail.FETCH_CACHE
        fetched_items = [call[3] for call in mailbox.calls
                         if call[0] == "uid" and call[1] == "FETCH"]
        assert fetched_items and all(item == mail.FETCH_CACHE for item in fetched_items)
        assert "PEEK" in mail.FETCH_CACHE
        by_uid = {entry["uid"]: entry for entry in entries}
        assert list(by_uid) == [9, 7, 4, 16, 13, 20]

        plain = by_uid[9]
        assert plain["date_text"] == "Wed, 09 Dec 2026 08:15:00 +0100"
        assert plain["sent_at"] == datetime(2026, 12, 9, 7, 15, tzinfo=UTC)
        assert plain["from_name"] == "Købmand"
        assert plain["from_addr"] == "shop@example.dk"
        assert plain["to_text"] == "me@example.dk"
        assert plain["subject"] == "Din ordre ær på vej"
        assert plain["message_id"] == "<plain-9@example.dk>"
        assert plain["unread"] is True
        assert plain["has_attachments"] is False
        assert plain["body_text"] == (
            "Hej Emil,\n\nDin ordre er pakket og sendt.\n\nMvh\nKøbmanden")

        invoice = by_uid[7]
        assert invoice["unread"] is False
        assert invoice["sent_at"] == datetime(2026, 12, 8, 8, 0, tzinfo=UTC)
        assert "Kære Emil" in invoice["body_text"]
        assert "Beløbet er 1.234,56 kr." in invoice["body_text"]
        assert invoice["subject"] == "En ny faktura fra banken"

        newsletter = by_uid[4]
        assert newsletter["date_text"] == ""
        assert newsletter["sent_at"] is None
        assert "Ugens nyheder" in newsletter["body_text"]
        assert "Der er tilbud på kaffe." in newsletter["body_text"]
        for unwanted in ("<", ">", "alert", "color:red", "Nyt fra butikken", "spor"):
            assert unwanted not in newsletter["body_text"], unwanted

        spoof = by_uid[13]
        assert spoof["from_addr"] is None  # decision 17
        # summary_of/parseaddr leaves the quoted encoded-word address out of the name.
        assert spoof["from_name"] == ""

        attached = by_uid[16]
        assert attached["has_attachments"] is True
        assert attached["body_text"] == "Fakturaen ligger ved."
        for unwanted in ("JVBERi0xLjQK", "faktura.pdf", "kvittering", "PNG-FIXTURE"):
            assert unwanted not in json.dumps(attached, ensure_ascii=False, default=str)

        long_entry = by_uid[20]
        assert len(long_entry["body_text"]) == cache_store.MAX_CACHE_BODY_CHARS
        assert long_entry["body_text"].startswith("word word")
    asyncio.run(exercise())


def test_cache_entries_truncates_body_to_max_text():
    async def exercise():
        mailbox = CacheMailbox({9: PLAIN}, unseen={9}, uidvalidity=77)
        with fake_imap(mailbox):
            entries = await mail.MailClient(ACCOUNT).perform(
                lambda client: mail.cache_entries(client, [9], max_text=20), mail.READ_FAILED,
            )
        assert len(entries) == 1
        assert entries[0]["body_text"] == "Hej Emil,\n\nDin ordre"
    asyncio.run(exercise())


def test_cache_entries_and_store_strip_nul_characters_from_text():
    raw = (
        "Date: Wed, 9 Dec 2026 08:15:00 +0100\r\n"
        "From: Nul Sender <nul@example.dk>\r\n"
        "To: me@example.dk\r\n"
        "Subject: Bad\x00Subject\r\n"
        "Message-ID: <nul-31@example.dk>\r\n"
        "\r\n"
        "Body\x00words.\r\n"
    )

    async def exercise():
        mailbox = CacheMailbox({31: raw}, unseen={31}, uidvalidity=77)
        with fake_imap(mailbox):
            entries = await mail.MailClient(ACCOUNT).perform(
                lambda client: mail.cache_entries(client, [31]), mail.READ_FAILED,
            )
        assert len(entries) == 1
        entry = entries[0]
        assert all("\x00" not in value for value in entry.values() if isinstance(value, str))
        assert entry["subject"] == "BadSubject"
        assert entry["body_text"] == "Bodywords."
        # The store also strips NUL from direct entries, which PostgreSQL text rejects.
        values = cache_store._cache_entry_values({
            "uid": 31, "subject": "Bad\x00Subject", "body_text": "Body\x00words.",
            "from_name": "Nul\x00", "to_text": "T\x00o", "message_id": "<nul\x0031>",
            "date_text": "Wed\x00, 9 Dec 2026",
        }, 1, "INBOX", 77, NOW)
        assert values is not None
        assert all("\x00" not in value for value in values.values() if isinstance(value, str))

    asyncio.run(exercise())


# --- Sync fakes ------------------------------------------------------------------------------


class FolderFake:
    def __init__(self, uidvalidity: int, messages: dict[int, str],
                 unseen: set[int] | None = None) -> None:
        self.mailbox = CacheMailbox(
            messages, unseen=set() if unseen is None else unseen, uidvalidity=uidvalidity)


class FakeCacheClient:
    """A MailClient-like object for the sync loop, running the real cache helpers on fakes."""

    def __init__(self, folders: dict[str, FolderFake], *, failing: set[str] | None = None,
                 error: Exception | None = None) -> None:
        self.folders_map = folders
        self.failing = set(failing or ())
        self.error = error
        self.performed: list[tuple[str, bool]] = []

    async def folders(self):
        return [mail.FolderInfo(name, mail.utf7_decoded(name), None)
                for name in self.folders_map]

    async def perform(self, work, failure, folder=None, *, readonly=True, timeout=None):
        name = folder or "INBOX"
        self.performed.append((name, readonly))
        if name in self.failing:
            raise self.error if self.error is not None else LookupError(failure)
        state = self.folders_map.get(name)
        if state is None:
            raise LookupError(mail.NO_FOLDER.format(folder=name, known=""))
        connection_class = state.mailbox.server(secure=True)
        connection = connection_class(HOST, 993)
        try:
            return work(connection)
        finally:
            connection.logout()


def factory_for(clients: dict[int, object]):
    """A client_factory returning the mapped fake for our accounts and empty for others."""

    async def open_client(account_id: int):
        if account_id in clients:
            value = clients[account_id]
            if isinstance(value, Exception):
                raise value
            return value
        return FakeCacheClient({})

    return open_client


class SyncConsole:
    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.box = SecretBox(Fernet.generate_key().decode())
        self.person = f"{SYNC_PREFIX}{uuid4().hex[:8]}"
        self.other = f"{SYNC_PREFIX}{uuid4().hex[:8]}"
        self.accounts: dict[str, int] = {}

    async def __aenter__(self):
        await self._cleanup()
        sealed = self.box.encrypt(PASSWORD)
        async with self.engine.begin() as connection:
            for key in (self.person, self.other):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:key, 'Cache fixture', 'adult', 'Europe/Copenhagen')"),
                    {"key": key})
            for name, person, kind, enabled, config in [
                ("own", self.person, "imap", True,
                 {"host": HOST, "username": USER}),
                ("other", self.other, "imap", True,
                 {"host": HOST, "username": "them@example.dk"}),
                ("disabled", self.person, "imap", False,
                 {"host": HOST, "username": "off@example.dk"}),
                ("calendar", self.person, "caldav", True,
                 {"url": "https://calendar.example/dav", "username": USER}),
            ]:
                self.accounts[name] = await connection.scalar(text("""
                    INSERT INTO person_accounts (person_key, kind, label, enabled, config, secret)
                    VALUES (:person, :kind, :label, :enabled, CAST(:config AS jsonb), :secret)
                    RETURNING id
                """), {"person": person, "kind": kind, "label": f"Mail {name}",
                       "enabled": enabled, "config": json.dumps(config), "secret": sealed})
        return self

    async def __aexit__(self, *_):
        await self._cleanup()
        await self.engine.dispose()

    async def _cleanup(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE :prefix"),
                {"prefix": f"{SYNC_PREFIX}%"})

    async def rows(self, account_id: int) -> list[dict]:
        async with self.engine.connect() as connection:
            result = await connection.execute(text("""
                SELECT uid, folder, uidvalidity, subject, body_text, has_attachments,
                       unread, sent_at, cached_at
                FROM mail_cache_messages WHERE account_id = :account ORDER BY uid DESC
            """), {"account": account_id})
            return [dict(row) for row in result.mappings()]

    async def state(self, account_id: int, folder: str = "INBOX") -> dict | None:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT uidvalidity, synced_at, cached_count FROM mail_cache_state
                WHERE account_id = :account AND folder = :folder
            """), {"account": account_id, "folder": folder})).mappings().first()
            return dict(row) if row is not None else None


# --- Sync tests (database gated) -------------------------------------------------------------


@requires_database
def test_sync_default_window_follows_preference_and_caches_enabled_accounts_folders():
    async def exercise():
        async with SyncConsole() as console:
            listed = await cache_store.accounts_to_sync(console.engine)
            ids = {row["id"] for row in listed}
            assert console.accounts["own"] in ids and console.accounts["other"] in ids
            assert console.accounts["disabled"] not in ids
            assert console.accounts["calendar"] not in ids
            assert [row["id"] for row in listed] == sorted(row["id"] for row in listed)

            inbox_messages = {
                1: message_with_date(1, date(2026, 12, 1), subject="Recent one"),
                2: message_with_date(2, date(2025, 11, 1), subject="Within 24 months"),
                3: message_with_date(3, date(2024, 6, 1), subject="Outside 24 months"),
                4: attachment_message_with_date(4, date(2026, 11, 1)),
                5: message_with_date(5, date(2026, 1, 15), subject="Within 12 not 3"),
            }
            archive_messages = {
                10: message_with_date(10, date(2026, 11, 15), subject="Archive note"),
            }
            inbox = FolderFake(100, inbox_messages, unseen={1, 5})
            archive = FolderFake(101, archive_messages)
            client = FakeCacheClient({"INBOX": inbox, "Archive": archive})
            factory = factory_for({console.accounts["own"]: client})

            with collected_logs() as records:
                more = await cache_sync.tick(
                    console.engine, SimpleNamespace(db=console.engine), now=NOW,
                    client_factory=factory,
                )
            assert more is False
            assert not [r for r in records if r.name.startswith("biflok.mailcache")
                        and PASSWORD in str(r.__dict__)]
            rows = {row["uid"]: row for row in await console.rows(console.accounts["own"])}
            assert set(rows) == {1, 4, 5, 10}
            assert inbox.mailbox.searches == [("SINCE", "21-Dec-2025")]
            assert archive.mailbox.searches == [("SINCE", "21-Dec-2025")]
            assert inbox.mailbox.stores == [] and archive.mailbox.stores == []
            assert all(call[2] is True for call in inbox.mailbox.calls if call[0] == "select")
            assert rows[4]["has_attachments"] is True
            assert rows[4]["body_text"] == "Message words 4."
            assert "JVBERi0xLjQK" not in rows[4]["body_text"]
            assert "faktura.pdf" not in rows[4]["body_text"]
            state = await console.state(console.accounts["own"])
            assert state["uidvalidity"] == 100 and state["cached_count"] == 3

            await cache_store.set_cache_months(console.engine, console.person, 3)
            more = await cache_sync.tick(
                console.engine, SimpleNamespace(db=console.engine), now=NOW,
                client_factory=factory,
            )
            assert more is False
            assert inbox.mailbox.searches[-1] == ("SINCE", "21-Sep-2026")
            rows = {row["uid"]: row for row in await console.rows(console.accounts["own"])}
            assert set(rows) == {1, 4, 10}
            assert (await console.state(console.accounts["own"]))["cached_count"] == 2

            await cache_store.set_cache_months(console.engine, console.person, 24)
            await cache_sync.tick(
                console.engine, SimpleNamespace(db=console.engine), now=NOW,
                client_factory=factory,
            )
            assert inbox.mailbox.searches[-1] == ("SINCE", "21-Dec-2024")
            rows = {row["uid"]: row for row in await console.rows(console.accounts["own"])}
            assert set(rows) == {1, 2, 4, 5, 10}
            assert 3 not in rows
            assert await cache_store.get_cache_months(console.engine, console.person) == 24
    asyncio.run(exercise())


@requires_database
def test_sync_second_pass_fetches_only_new_uids_and_preserves_rows():
    async def exercise():
        async with SyncConsole() as console:
            inbox = FolderFake(100, {
                1: message_with_date(1, date(2026, 12, 1), subject="First"),
                2: message_with_date(2, date(2026, 11, 1), subject="Second"),
            })
            client = FakeCacheClient({"INBOX": inbox})
            factory = factory_for({console.accounts["own"]: client})
            await cache_sync.tick(
                console.engine, SimpleNamespace(db=console.engine), now=NOW,
                client_factory=factory,
            )
            before = {row["uid"]: row for row in await console.rows(console.accounts["own"])}
            assert set(before) == {1, 2}

            inbox.mailbox.messages[3] = message_with_date(3, date(2026, 12, 20))
            inbox.mailbox.calls.clear()
            later = NOW + timedelta(hours=1)
            more = await cache_sync.tick(
                console.engine, SimpleNamespace(db=console.engine), now=later,
                client_factory=factory,
            )
            assert more is False
            raw_fetches = [call[2] for call in inbox.mailbox.calls
                           if call[0] == "uid" and call[1] == "FETCH"
                           and call[3] == mail.FETCH_CACHE]
            assert raw_fetches == ["3"]
            after = {row["uid"]: row for row in await console.rows(console.accounts["own"])}
            assert set(after) == {1, 2, 3}
            assert after[1]["cached_at"] == before[1]["cached_at"]
            assert after[1]["subject"] == "First"
            assert after[3]["cached_at"] == later
            state = await console.state(console.accounts["own"])
            assert state["synced_at"] == later and state["cached_count"] == 3
    asyncio.run(exercise())


@requires_database
def test_sync_removes_expunged_uids_and_replaces_rows_on_uidvalidity_change():
    async def exercise():
        async with SyncConsole() as console:
            inbox = FolderFake(100, {
                1: message_with_date(1, date(2026, 12, 1)),
                2: message_with_date(2, date(2026, 12, 2)),
                3: message_with_date(3, date(2026, 12, 3)),
            })
            client = FakeCacheClient({"INBOX": inbox})
            factory = factory_for({console.accounts["own"]: client})
            await cache_sync.tick(
                console.engine, SimpleNamespace(db=console.engine), now=NOW,
                client_factory=factory,
            )
            assert {row["uid"] for row in await console.rows(console.accounts["own"])} == {
                1, 2, 3}

            del inbox.mailbox.messages[2]
            await cache_sync.tick(
                console.engine, SimpleNamespace(db=console.engine), now=NOW,
                client_factory=factory,
            )
            assert {row["uid"] for row in await console.rows(console.accounts["own"])} == {1, 3}

            inbox.mailbox.uidvalidity = 200
            await cache_sync.tick(
                console.engine, SimpleNamespace(db=console.engine), now=NOW,
                client_factory=factory,
            )
            rows = await console.rows(console.accounts["own"])
            assert {row["uid"] for row in rows} == {1, 3}
            assert {row["uidvalidity"] for row in rows} == {200}
            state = await console.state(console.accounts["own"])
            assert state["uidvalidity"] == 200 and state["cached_count"] == 2
    asyncio.run(exercise())


@requires_database
def test_sync_truncates_batches_and_reports_more_until_all_are_cached():
    async def exercise():
        async with SyncConsole() as console:
            messages = {uid: message_with_date(uid, date(2026, 12, uid))
                        for uid in range(1, 6)}
            inbox = FolderFake(100, messages)
            client = FakeCacheClient({"INBOX": inbox})
            factory = factory_for({console.accounts["own"]: client})
            more = await cache_sync.tick(
                console.engine, SimpleNamespace(db=console.engine), now=NOW,
                batch_size=2, client_factory=factory,
            )
            assert more is True
            assert {row["uid"] for row in await console.rows(console.accounts["own"])} == {5, 4}
            more = await cache_sync.tick(
                console.engine, SimpleNamespace(db=console.engine), now=NOW,
                batch_size=2, client_factory=factory,
            )
            assert more is True
            assert {row["uid"] for row in await console.rows(console.accounts["own"])} == {
                5, 4, 3, 2}
            more = await cache_sync.tick(
                console.engine, SimpleNamespace(db=console.engine), now=NOW,
                batch_size=2, client_factory=factory,
            )
            assert more is False
            assert {row["uid"] for row in await console.rows(console.accounts["own"])} == {
                5, 4, 3, 2, 1}
    asyncio.run(exercise())


@requires_database
def test_sync_folder_and_account_errors_are_isolated_without_logging_content():
    async def exercise():
        async with SyncConsole() as console:
            inbox = FolderFake(100, {
                1: message_with_date(
                    1, date(2026, 12, 1), subject="Weekend plans",
                    body="private body text for hugo@example.org"),
            })
            leak = f"{SECRET} Weekend plans hugo@example.org private body text"
            client = FakeCacheClient(
                {"Archive": FolderFake(101, {}), "INBOX": inbox},
                failing={"Archive"}, error=LookupError(leak),
            )
            factory = factory_for({
                console.accounts["own"]: client,
                console.accounts["other"]: RuntimeError(leak),
            })
            with collected_logs() as records:
                more = await cache_sync.tick(
                    console.engine, SimpleNamespace(db=console.engine), now=NOW,
                    client_factory=factory,
                )
            assert more is False
            assert {row["uid"] for row in await console.rows(console.accounts["own"])} == {1}
            ours = [record for record in records
                    if record.name.startswith("biflok.mailcache")]
            assert any("could not sync folder" in record.getMessage() for record in ours)
            assert any("could not open account" in record.getMessage() for record in ours)
            for record in ours:
                carried = record.getMessage() + " " + json.dumps(
                    {key: str(value) for key, value in record.__dict__.items()})
                for forbidden in (PASSWORD, SECRET, "Weekend plans", "hugo@example.org",
                                  "private body text"):
                    assert forbidden not in carried, (forbidden, carried)
            for record in ours:
                if record.getMessage() == "Mail cache could not sync folder":
                    assert record.__dict__.get("account_id") == console.accounts["own"]
                    assert record.__dict__.get("kind") == "LookupError"
    asyncio.run(exercise())


# --- API Console -----------------------------------------------------------------------------


class CacheConsole:
    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="mailcache-fixture-key",
            primary=Backend(url="http://model.test/v1", model="fixture-primary"),
            fallback=Backend(url="http://fallback.test/v1", model="fixture-fallback"),
        )
        self.app.state.secret_box = SecretBox(Fernet.generate_key().decode())
        self.people = [f"{API_PREFIX}{uuid4().hex[:8]}" for _ in range(2)]
        self.usernames = [f"{API_PREFIX}user-{uuid4().hex[:8]}" for _ in range(4)]
        self.accounts: dict[str, int] = {}
        self.box = FakeMailbox({9: PLAIN, 15: SEEN_MESSAGE}, unseen={9, 15},
                               uidvalidity=UIDVALIDITY)
        self._imap = fake_imap(self.box)

    @property
    def own(self):
        return self.people[0]

    @property
    def other(self):
        return self.people[1]

    async def __aenter__(self):
        self._imap.__enter__()
        await self._cleanup()
        sealed = self.app.state.secret_box.encrypt(SECRET)
        async with self.engine.begin() as connection:
            for key, username in zip(self.people, self.usernames[:2]):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:key, 'Cache fixture', 'adult', 'Europe/Copenhagen')"),
                    {"key": key})
                await connection.execute(text(
                    "INSERT INTO person_identities (person_key, kind, value, trust) "
                    "VALUES (:key, 'console_user', :username, 'verified')"),
                    {"key": key, "username": username})
            await connection.execute(text(
                "INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:key, 'console_user', :username, 'verified')"),
                {"key": self.other, "username": self.usernames[2]})
            for username, role in zip(self.usernames, ("viewer", "viewer", "admin", "viewer")):
                await connection.execute(text(
                    "INSERT INTO local_users (username, role, password_hash) "
                    "VALUES (:username, :role, 'not-a-real-hash')"),
                    {"username": username, "role": role})
            for name, person, config, enabled in [
                ("own", self.own, {"host": "imap.example", "username": "me@example.dk"}, True),
                ("alias", self.own, {"host": "imap.example", "username": "alias@example.dk",
                                     "folder": "Archive"}, True),
                ("off", self.own, {"host": "imap.example", "username": "off@example.dk"}, False),
                ("foreign", self.other, {"host": "imap.example", "username": "them@example.dk"},
                 True),
            ]:
                self.accounts[name] = await connection.scalar(text("""
                    INSERT INTO person_accounts (person_key, kind, label, enabled, config, secret)
                    VALUES (:person, 'imap', :label, :enabled, CAST(:config AS jsonb), :secret)
                    RETURNING id
                """), {"person": person, "label": f"Mail {name}", "enabled": enabled,
                       "config": json.dumps(config), "secret": sealed})
        return self

    async def __aexit__(self, *_):
        self._imap.__exit__(None, None, None)
        await self._cleanup()
        await self.engine.dispose()

    async def _cleanup(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM local_users WHERE username LIKE :prefix"),
                {"prefix": f"{API_PREFIX}%"})
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE :prefix"), {"prefix": f"{API_PREFIX}%"})

    async def request(self, method: str, path: str, *, user: int = 0, role: str = "viewer",
                      **kwargs):
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": self.usernames[user], "role": role}
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                         base_url="http://console.test") as api:
                return await getattr(api, method)(f"{BASE}{path}", **kwargs)
        finally:
            self.app.dependency_overrides.clear()

    async def seed_cached(
        self, account_id: int, *, folder: str = "INBOX", uid: int = 1,
        uidvalidity: int = UIDVALIDITY, from_name: str = "Sender",
        from_addr: str | None = "sender@example.dk", to_text: str = "me@example.dk",
        subject: str = "Subject", body_text: str = "Body words", unread: bool = False,
        has_attachments: bool = False,
        sent_at: datetime | None = datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
        cached_at: datetime | None = None, message_id: str | None = None,
        date_text: str | None = "Tue, 01 Dec 2026 10:00:00 +0000",
    ) -> None:
        now = datetime.now(UTC) if cached_at is None else cached_at
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO mail_cache_messages (
                    account_id, folder, uidvalidity, uid, message_id, date_text, sent_at,
                    from_name, from_addr, to_text, subject, body_text, has_attachments,
                    unread, cached_at, updated_at
                ) VALUES (
                    :account, :folder, :uidvalidity, :uid,
                    CAST(:message_id AS text), CAST(:date_text AS text),
                    CAST(:sent_at AS timestamptz), :from_name, CAST(:from_addr AS text),
                    :to_text, :subject, :body_text, CAST(:has_attachments AS boolean),
                    CAST(:unread AS boolean), CAST(:cached_at AS timestamptz),
                    CAST(:cached_at AS timestamptz)
                )
            """), {
                "account": account_id, "folder": folder, "uidvalidity": uidvalidity,
                "uid": uid, "message_id": message_id or f"<cache-{uid}@example.com>",
                "date_text": date_text, "sent_at": sent_at, "from_name": from_name,
                "from_addr": from_addr, "to_text": to_text, "subject": subject,
                "body_text": body_text, "has_attachments": has_attachments,
                "unread": unread, "cached_at": now,
            })

    async def cached(self, account_id: int, folder: str | None = None) -> list[dict]:
        query = ("SELECT uid, folder, uidvalidity, subject, unread, body_text, "
                 "sent_at, cached_at, has_attachments FROM mail_cache_messages "
                 "WHERE account_id = :account")
        params: dict = {"account": account_id}
        if folder is not None:
            query += " AND folder = :folder"
            params["folder"] = folder
        query += " ORDER BY uid DESC"
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(query), params)
            return [dict(row) for row in rows.mappings()]

    async def triaged(self, uid: int, *, uidvalidity: int = UIDVALIDITY, **values) -> int:
        profile = await triage_store.create_profile(
            self.engine, self.own,
            ProfileCreate(account_id=self.accounts["own"], name=f"Triage {uuid4().hex[:6]}"),
            created_by="tester")
        item_id = await triage_store.insert_new(
            self.engine, profile.id, uidvalidity, uid,
            {"subject": "Seeded", "from_addr": "sender@example.com"})
        assert item_id is not None
        if values:
            assignments = ", ".join(f"{key} = :{key}" for key in values)
            async with self.engine.begin() as connection:
                await connection.execute(text(
                    f"UPDATE mail_triage_items SET {assignments} WHERE id = :id"),
                    {"id": item_id, **values})
        return item_id


def run(coroutine):
    return asyncio.run(coroutine)


# --- API tests (database gated) --------------------------------------------------------------


@requires_database
def test_cache_settings_default_choices_isolation_and_invalid_values():
    async def exercise():
        async with CacheConsole() as console:
            default = await console.request("get", "/cache")
            assert default.status_code == 200 and default.json() == {"months": 12}
            for months in (3, 6, 12, 24):
                saved = await console.request("put", "/cache", json={"months": months})
                assert saved.status_code == 200 and saved.json() == {"months": months}
                assert (await console.request("get", "/cache")).json() == {"months": months}
            for bad in (0, 13, True, "3", "12", 3.0):
                invalid = await console.request("put", "/cache", json={"months": bad})
                assert invalid.status_code == 422, (bad, invalid.text)
            extra = await console.request("put", "/cache", json={"months": 3, "extra": 1})
            assert extra.status_code == 422
            await console.request("put", "/cache", json={"months": 3})
            other = await console.request("get", "/cache", user=2, role="admin")
            assert other.status_code == 200 and other.json() == {"months": 12}
            unlinked = await console.request("get", "/cache", user=3)
            assert unlinked.status_code == 404
            assert (await console.request("put", "/cache", json={"months": 3},
                                          user=3)).status_code == 404
            async with console.engine.connect() as connection:
                stored = await connection.scalar(text(
                    "SELECT value FROM person_preferences WHERE person_key = :person "
                    "AND key = :key"), {"person": console.own,
                                        "key": cache_store.PREFERENCE_KEY})
            assert stored == 3
            assert console.box.calls == []
    run(exercise())


@requires_database
def test_cache_put_prunes_old_rows_for_persons_accounts_only():
    async def exercise():
        async with CacheConsole() as console:
            old = datetime.now(UTC) - timedelta(days=400)
            recent = datetime.now(UTC) - timedelta(days=10)
            own = console.accounts["own"]
            alias = console.accounts["alias"]
            foreign = console.accounts["foreign"]
            await console.seed_cached(own, uid=1, sent_at=old, subject="Old sent")
            await console.seed_cached(own, uid=2, sent_at=None, cached_at=old,
                                      subject="Old cached")
            await console.seed_cached(own, uid=3, sent_at=recent, subject="Recent")
            await console.seed_cached(alias, uid=4, sent_at=old, subject="Alias old")
            await console.seed_cached(foreign, uid=5, sent_at=old, subject="Foreign old")
            saved = await console.request("put", "/cache", json={"months": 3})
            assert saved.status_code == 200 and saved.json() == {"months": 3}
            assert [row["uid"] for row in await console.cached(own)] == [3]
            assert await console.cached(alias) == []
            assert [row["uid"] for row in await console.cached(foreign)] == [5]
            assert console.box.calls == []
    run(exercise())


@requires_database
def test_cached_messages_search_fields_terms_unread_paging_order_and_no_imap():
    async def exercise():
        async with CacheConsole() as console:
            account = console.accounts["own"]
            await console.seed_cached(
                account, uid=10, from_name="Bank Nord", from_addr="billing@bank.example",
                to_text="Alice <alice@example.dk>", subject="Invoice due",
                body_text="Your payment is due now", unread=True,
            )
            await console.seed_cached(
                account, uid=11, from_name="News", from_addr="news@example.dk",
                to_text="me@example.dk", subject="Weekly digest",
                body_text="Coffee offer this week", unread=False,
            )
            await console.seed_cached(
                account, uid=12, from_name="Attach", from_addr="file@example.dk",
                to_text="me@example.dk", subject="File",
                body_text="See the attached file.", unread=True, has_attachments=True,
            )
            await console.seed_cached(
                account, folder="Archive", uid=13, from_name="Archive",
                from_addr="old@example.dk", to_text="me@example.dk",
                subject="Bank archive", body_text="Old payment",
            )
            path = f"/accounts/{account}/messages/cached"
            with patch.object(mailsend_api, "_client",
                              side_effect=AssertionError("IMAP client must not be created")):
                default = await console.request("get", path)
                assert default.status_code == 200, default.text
                body = default.json()
                assert set(body) == {"messages", "next_offset"}
                rows = body["messages"]
                assert [row["uid"] for row in rows] == [12, 11, 10]
                assert set(rows[0]) == {
                    "uid", "folder", "date", "from_name", "from_addr", "to", "subject",
                    "unread", "has_attachments", "triage"}
                assert all(row["folder"] == "INBOX" for row in rows)
                assert "body_text" not in default.text and "payment is due" not in default.text
                assert rows[0]["has_attachments"] is True
                assert rows[0]["date"] == "Tue, 01 Dec 2026 10:00:00 +0000"

                # folder isolation and INBOX case folding
                archive = await console.request("get", path, params={"folder": "Archive"})
                assert [row["uid"] for row in archive.json()["messages"]] == [13]
                inbox_lower = await console.request("get", path, params={"folder": "inbox"})
                assert [row["uid"] for row in inbox_lower.json()["messages"]] == [12, 11, 10]

                # each searchable field, case-insensitively, and AND across terms
                async def search(q, **params):
                    answer = await console.request("get", path, params={"q": q, **params})
                    assert answer.status_code == 200, (q, answer.text)
                    return [row["uid"] for row in answer.json()["messages"]]

                assert await search("bank") == [10]
                assert await search("BANK") == [10]
                assert await search("billing@bank") == [10]
                assert await search("alice@example") == [10]
                assert await search("invoice") == [10]
                assert await search("payment") == [10]
                assert await search("BANK PAYMENT") == [10]
                assert await search("  bank   payment ") == [10]
                assert await search("bank coffee") == []
                assert await search("   ") == [12, 11, 10]
                assert await search("JVBERi0xLjQK") == []
                assert await search("ATTACHMENT-FIXTURE-BODY") == []
                assert await search("faktura.pdf") == []

                # unread filter
                unread = await console.request("get", path, params={"unread": "true"})
                assert [row["uid"] for row in unread.json()["messages"]] == [12, 10]
                read = await console.request("get", path, params={"unread": "false"})
                assert [row["uid"] for row in read.json()["messages"]] == [12, 11, 10]
                unread_q = await console.request(
                    "get", path, params={"q": "payment", "unread": "true"})
                assert [row["uid"] for row in unread_q.json()["messages"]] == [10]

                # paging and next_offset
                page = await console.request("get", path, params={"limit": 2})
                assert page.json()["next_offset"] == 2
                assert [row["uid"] for row in page.json()["messages"]] == [12, 11]
                rest = await console.request(
                    "get", path, params={"limit": 2, "offset": 2})
                assert rest.json()["next_offset"] is None
                assert [row["uid"] for row in rest.json()["messages"]] == [10]
                one = await console.request("get", path, params={"limit": 1})
                assert one.json()["next_offset"] == 1

                # validation: ASCII-only q, length, query bounds
                accented = await console.request("get", path, params={"q": "æble"})
                assert accented.status_code == 422
                assert accented.json()["detail"] == mailsend_api.ASCII_ONLY
                too_long = await console.request(
                    "get", path, params={"q": "x" * 201})
                assert too_long.status_code == 422
                too_many = await console.request("get", path, params={"limit": 51})
                assert too_many.status_code == 422
                bad_offset = await console.request("get", path, params={"offset": -1})
                assert bad_offset.status_code == 422
                bad_folder = await console.request(
                    "get", path, params={"folder": "INBOX\r\nX"})
                assert bad_folder.status_code == 422
            assert console.box.calls == []
    run(exercise())


@requires_database
def test_cached_messages_default_folder_config_folder_and_inbox_case():
    async def exercise():
        async with CacheConsole() as console:
            own = console.accounts["own"]
            alias = console.accounts["alias"]
            await console.seed_cached(own, folder="INBOX", uid=1, subject="Upper")
            await console.seed_cached(own, folder="inbox", uid=2, subject="Lower")
            await console.seed_cached(own, folder="Archive", uid=3, subject="Archive row")
            await console.seed_cached(alias, folder="Archive", uid=4, subject="Alias archive")
            await console.seed_cached(alias, folder="INBOX", uid=5, subject="Alias inbox")

            default = await console.request("get", f"/accounts/{own}/messages/cached")
            assert [row["uid"] for row in default.json()["messages"]] == [2, 1]
            lower = await console.request(
                "get", f"/accounts/{own}/messages/cached", params={"folder": "inbox"})
            assert [row["uid"] for row in lower.json()["messages"]] == [2, 1]
            archive = await console.request(
                "get", f"/accounts/{own}/messages/cached", params={"folder": "Archive"})
            assert [row["uid"] for row in archive.json()["messages"]] == [3]
            # The alias account's config names Archive as its default folder.
            alias_default = await console.request(
                "get", f"/accounts/{alias}/messages/cached")
            assert [row["uid"] for row in alias_default.json()["messages"]] == [4]
            assert console.box.calls == []
    run(exercise())


@requires_database
def test_cached_messages_ownership_is_404_for_foreign_disabled_unknown_and_admin():
    async def exercise():
        async with CacheConsole() as console:
            for account, user, role in [
                (console.accounts["foreign"], 0, "viewer"),
                (console.accounts["foreign"], 0, "admin"),
                (console.accounts["own"], 2, "admin"),
                (console.accounts["off"], 0, "viewer"),
                (999_999_999, 0, "viewer"),
                (console.accounts["own"], 3, "admin"),
            ]:
                answer = await console.request(
                    "get", f"/accounts/{account}/messages/cached", user=user, role=role)
                assert answer.status_code == 404, (account, user, role, answer.text)
            assert console.box.calls == []
    run(exercise())


@requires_database
def test_cached_messages_attach_the_triage_overlay_by_folder_and_uidvalidity():
    async def exercise():
        async with CacheConsole() as console:
            account = console.accounts["own"]
            item_id = await console.triaged(15, state="done", important=True, upgraded=False)
            await console.triaged(16, uidvalidity=UIDVALIDITY + 1, state="done",
                                  important=True, upgraded=False)
            await console.seed_cached(account, uid=15, subject="SV: Weekend plans")
            await console.seed_cached(account, uid=16, subject="Other validity")
            await console.seed_cached(account, uid=17, subject="No item")
            answer = await console.request("get", f"/accounts/{account}/messages/cached")
            assert answer.status_code == 200, answer.text
            rows = {row["uid"]: row for row in answer.json()["messages"]}
            assert rows[15]["triage"] == {
                "item_id": item_id, "decision": "important", "important": True}
            assert rows[16]["triage"] is None
            assert rows[17]["triage"] is None
            assert console.box.calls == []
    run(exercise())


@requires_database
def test_cached_route_does_not_shadow_message_detail_and_live_list_still_uses_imap():
    async def exercise():
        async with CacheConsole() as console:
            account = console.accounts["own"]
            await console.seed_cached(account, uid=9, subject="From cache")
            cached = await console.request("get", f"/accounts/{account}/messages/cached")
            assert cached.status_code == 200, cached.text
            assert [row["uid"] for row in cached.json()["messages"]] == [9]
            assert console.box.calls == []
            detail = await console.request("get", f"/accounts/{account}/messages/9")
            assert detail.status_code == 200, detail.text
            assert detail.json()["subject"] == "Din ordre ær på vej"
            assert console.box.searches or console.box.calls
            console.box.calls.clear()
            live = await console.request("get", f"/accounts/{account}/messages")
            assert live.status_code == 200, live.text
            assert [row["uid"] for row in live.json()["messages"]] == [15, 9]
            assert live.json()["messages"][0]["subject"] == "Seen toggle fixture"
            assert console.box.searches == [("ALL",)]
            assert console.box.stores == []
    run(exercise())


@requires_database
def test_seen_toggle_also_updates_the_cached_unread_flag():
    async def exercise():
        async with CacheConsole() as console:
            account = console.accounts["own"]
            await console.seed_cached(account, uid=15, unread=True, subject="Toggle")
            await console.seed_cached(
                console.accounts["foreign"], uid=15, unread=True, subject="Foreign toggle")
            path = f"/accounts/{account}/messages/15/seen"
            read = await console.request("post", path, json={"folder": "INBOX", "seen": True})
            assert read.status_code == 200, read.text
            assert read.json() == {"unread": False}
            rows = await console.cached(account, folder="INBOX")
            assert rows[0]["unread"] is False
            foreign = await console.cached(console.accounts["foreign"])
            assert foreign[0]["unread"] is True
            unread = await console.request(
                "post", path, json={"folder": "INBOX", "seen": False})
            assert unread.status_code == 200, unread.text
            assert unread.json() == {"unread": True}
            rows = await console.cached(account, folder="INBOX")
            assert rows[0]["unread"] is True
    run(exercise())


@requires_database
def test_mail_cache_migration_tables_columns_and_indexes_exist():
    async def read():
        engine = create_async_engine(database_url())
        try:
            async with engine.connect() as connection:
                tables = {row[0] for row in await connection.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))}
                columns = {row[0] for row in await connection.execute(text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'mail_cache_messages'"))}
                state_columns = {row[0] for row in await connection.execute(text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'mail_cache_state'"))}
                indexes = {row[0] for row in await connection.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                    "AND tablename IN ('mail_cache_messages', 'mail_cache_state')"))}
            return tables, columns, state_columns, indexes
        finally:
            await engine.dispose()

    tables, columns, state_columns, indexes = asyncio.run(read())
    assert {"mail_cache_state", "mail_cache_messages"} <= tables
    assert columns == {
        "account_id", "folder", "uidvalidity", "uid", "message_id", "date_text",
        "sent_at", "from_name", "from_addr", "to_text", "subject", "body_text",
        "has_attachments", "unread", "cached_at", "updated_at",
    }
    assert state_columns == {
        "account_id", "folder", "uidvalidity", "synced_at", "cached_count",
    }
    assert {"mail_cache_messages_folder_idx", "mail_cache_messages_sent_idx"} <= indexes


if __name__ == "__main__":
    pytest.main([__file__])
